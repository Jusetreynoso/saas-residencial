from decimal import Decimal
from django.utils import timezone
from django.db import transaction
from .models import (
    Factura, Usuario, FacturaSaaS, Gasto, Residencial,
    AumentoCuotaProgramado, DetalleAumentoCuota, Bitacora, Amonestacion, GestionMora
)
from django.db.models import Sum, Q

def procesar_pago_fifo(usuario: Usuario, monto: Decimal, tipo_pago: str) -> dict:
    """
    Procesa un abono/pago usando el algoritmo FIFO (First In, First Out).
    Aplica el monto a las facturas pendientes más antiguas primero.
    Si sobra dinero, lo guarda en el bolsillo correspondiente del usuario.
    
    Retorna:
        dict: {
            "facturas_pagadas": int,
            "sobrante": Decimal,
            "bolsillo_afectado": str
        }
    """
    with transaction.atomic():
        monto_disponible = Decimal(monto)
        
        # 1. Determinar los tipos de factura a pagar
        if tipo_pago == 'GAS':
            tipos_filtro = ['GAS']
        elif tipo_pago == 'AMONESTACION':
            tipos_filtro = ['AMONESTACION']
        else:
            tipos_filtro = ['CUOTA', 'AMONESTACION']

        # 2. Buscar facturas pendientes ordenadas por fecha de vencimiento (más vieja primero)
        filtro_usuario = Q(usuario=usuario)
        if usuario.apartamento and 'AMONESTACION' in tipos_filtro:
            filtro_usuario = filtro_usuario | Q(tipo='AMONESTACION', usuario__apartamento=usuario.apartamento)

        facturas_pendientes = Factura.objects.filter(
            filtro_usuario,
            estado='PENDIENTE',
            tipo__in=tipos_filtro
        ).order_by('fecha_vencimiento', 'id')
        
        facturas_pagadas_count = 0
        
        # 3. Algoritmo Mata-Deudas (FIFO)
        for factura in facturas_pendientes:
            if monto_disponible <= 0:
                break
                
            deuda = factura.saldo_pendiente if factura.saldo_pendiente is not None else factura.monto
            
            if monto_disponible >= deuda:
                monto_disponible -= deuda
                factura.saldo_pendiente = 0
                factura.monto_pagado = (factura.monto_pagado or 0) + deuda
                factura.estado = 'PAGADO'
                factura.fecha_pago = timezone.now().date()
                factura.save()
                facturas_pagadas_count += 1
            else:
                factura.saldo_pendiente = deuda - monto_disponible
                factura.monto_pagado = (factura.monto_pagado or 0) + monto_disponible
                monto_disponible = 0
                factura.save()
                
        # 4. Guardar el sobrante en el bolsillo correcto
        bolsillo_nombre = ""
        if monto_disponible > 0:
            if tipo_pago == 'GAS':
                saldo_actual = usuario.saldo_favor_gas or Decimal(0)
                usuario.saldo_favor_gas = saldo_actual + monto_disponible
                bolsillo_nombre = "Gas"
            else:
                saldo_actual = usuario.saldo_favor_mantenimiento or Decimal(0)
                usuario.saldo_favor_mantenimiento = saldo_actual + monto_disponible
                bolsillo_nombre = "Mantenimiento"
            usuario.save()
            
        return {
            "facturas_pagadas": facturas_pagadas_count,
            "sobrante": monto_disponible,
            "bolsillo_afectado": bolsillo_nombre
        }

class AnaliticaSaaSService:
    @staticmethod
    def obtener_ingresos_globales_residenciales():
        resultado = Factura.objects.filter(estado='PAGADO').aggregate(total=Sum('monto_pagado'))
        return resultado['total'] or Decimal('0.00')

    @staticmethod
    def obtener_gastos_globales():
        resultado = Gasto.objects.aggregate(total=Sum('monto'))
        return resultado['total'] or Decimal('0.00')

    @staticmethod
    def obtener_rentabilidad_saas():
        resultado = FacturaSaaS.objects.filter(estado='PAGADA').aggregate(total=Sum('monto'))
        return resultado['total'] or Decimal('0.00')

    @staticmethod
    def obtener_mr_estimado():
        # Sumamos la mensualidad de todas las suscripciones activas
        from .models import SuscripcionResidencial
        suscripciones = SuscripcionResidencial.objects.filter(estado='ACTIVA')
        mrr_total = Decimal('0.00')
        for s in suscripciones:
            base = s.plan.precio_por_apartamento * s.residencial.apartamentos.count()
            # Faltaría sumar administradores extra y servicios adicionales si aplica
            mrr_total += base
        return mrr_total


def aplicar_aumentos_cuota_pendientes(residencial, fecha_referencia=None, usuario_ejecutor=None) -> int:
    """
    Aplica aumentos de cuota programados cuyo mes_vigencia <= mes de fecha_referencia.
    Usa transacción atómica y bloqueo de filas para evitar doble aplicación.
    Retorna la cantidad de aumentos programados aplicados.
    """
    ahora = timezone.now()
    fecha_ref = fecha_referencia or ahora.date()
    primer_dia_mes = fecha_ref.replace(day=1)

    aplicados = 0
    with transaction.atomic():
        aumentos = AumentoCuotaProgramado.objects.select_for_update().filter(
            residencial=residencial,
            estado='PROGRAMADO',
            mes_vigencia__lte=primer_dia_mes
        ).order_by('mes_vigencia', 'id')

        for aumento in aumentos:
            detalles = aumento.detalles.select_related('apartamento').select_for_update().filter(estado='PROGRAMADO')
            aptos_actualizados = 0
            for detalle in detalles:
                apto = detalle.apartamento
                cuota_anterior = apto.monto_cuota
                cuota_nueva = aumento.calcular_nueva_cuota(cuota_anterior)

                apto.monto_cuota = cuota_nueva
                apto.save(update_fields=['monto_cuota'])

                detalle.cuota_anterior = cuota_anterior
                detalle.cuota_nueva = cuota_nueva
                detalle.estado = 'APLICADO'
                detalle.fecha_aplicacion = ahora
                detalle.save(update_fields=['cuota_anterior', 'cuota_nueva', 'estado', 'fecha_aplicacion'])
                aptos_actualizados += 1

            aumento.estado = 'APLICADO'
            aumento.fecha_aplicacion = ahora
            aumento.save(update_fields=['estado', 'fecha_aplicacion'])
            aplicados += 1

            origen = usuario_ejecutor.username if usuario_ejecutor else "Robot Cobrador"
            Bitacora.objects.create(
                residencial=residencial,
                usuario=usuario_ejecutor,
                modulo='FINANZAS',
                accion=(
                    f"Aplicó aumento programado #{aumento.id} (vigencia {aumento.mes_vigencia.strftime('%Y-%m')}, "
                    f"{aumento.get_tipo_aumento_display()}: {aumento.valor}) a {aptos_actualizados} apartamentos "
                    f"[ejecutado por: {origen}]."
                ),
                nivel='INFO'
            )

    return aplicados


def generar_factura_saas_para_suscripcion(
    suscripcion,
    periodo,
    fecha_vencimiento,
    concepto=None,
    monto=None,
    usuario_ejecutor=None
):
    """
    Genera una FacturaSaaS para una suscripción ACTIVA en un período dado (primer día del mes).
    Retorna (factura, created). Si ya existe una factura no cancelada para (residencial, periodo),
    retorna (factura_existente, False) sin duplicar.
    """
    if suscripcion.estado != 'ACTIVA':
        raise ValueError(
            f"Solo se pueden facturar suscripciones ACTIVAS (estado actual: {suscripcion.get_estado_display()})."
        )

    periodo_norm = periodo.replace(day=1)
    monto_final = Decimal(monto) if monto is not None else suscripcion.calcular_mensualidad()
    if monto_final <= 0:
        raise ValueError("El monto de la factura SaaS debe ser mayor a 0.")

    concepto_final = (concepto or "").strip() or f"Mensualidad SaaS - {periodo_norm.strftime('%m/%Y')}"

    with transaction.atomic():
        existente = FacturaSaaS.objects.select_for_update().filter(
            residencial=suscripcion.residencial,
            periodo=periodo_norm
        ).exclude(estado='CANCELADA').first()

        if existente:
            return existente, False

        factura = FacturaSaaS.objects.create(
            residencial=suscripcion.residencial,
            suscripcion=suscripcion,
            concepto=concepto_final[:200],
            periodo=periodo_norm,
            monto=monto_final,
            fecha_vencimiento=fecha_vencimiento,
            estado='PENDIENTE'
        )

        origen = usuario_ejecutor.username if usuario_ejecutor else "Sistema (Automático)"
        Bitacora.objects.create(
            residencial=suscripcion.residencial,
            usuario=usuario_ejecutor,
            modulo='SAAS',
            accion=(
                f"Generó factura SaaS #{factura.id} ({factura.concepto}) por ${factura.monto:,.2f} "
                f"[origen: {origen}]."
            ),
            nivel='INFO'
        )
        return factura, True


def obtener_suspension_activa_apartamento(apartamento, fecha=None):
    """
    Retorna la Amonestacion de suspensión vigente para un apartamento en la fecha indicada
    (o None si no existe).
    """
    if not apartamento:
        return None
    fecha_ref = fecha or timezone.now().date()
    return Amonestacion.objects.filter(
        apartamento=apartamento,
        estado='ACTIVA',
        tipo__in=['SUSPENSION', 'AMBAS'],
        fecha_inicio_suspension__lte=fecha_ref,
        fecha_fin_suspension__gte=fecha_ref
    ).order_by('-fecha_fin_suspension').first()


def _rol_ejecutor_efectivo(usuario):
    if usuario.is_superuser or usuario.rol == 'SUPERADMIN':
        return 'SUPERADMIN'
    return usuario.rol


def tiene_gestion_mora_activa(apartamento, mes_fecha) -> bool:
    if not apartamento or not mes_fecha:
        return False
    mes_norm = mes_fecha.replace(day=1)
    return GestionMora.objects.filter(
        apartamento=apartamento,
        mes=mes_norm,
        estado='ACTIVO'
    ).exists()


def aplicar_gestion_mora(residencial, apartamentos, mes, tipo, motivo, usuario, monto_nuevo=None):
    """
    Aplica CONDONACION (a $0) o AJUSTE (a monto_nuevo) sobre la mora de un mes específico
    para uno o varios apartamentos, sin alterar la cuota original ni afectar otros meses.
    """
    mes_norm = mes.replace(day=1)
    motivo_limpio = (motivo or '').strip()
    if not motivo_limpio:
        raise ValueError("El motivo es obligatorio.")

    if tipo == 'CONDONACION':
        mora_nueva_objetivo = Decimal('0.00')
    elif tipo == 'AJUSTE':
        if monto_nuevo is None or Decimal(monto_nuevo) < Decimal('0.00'):
            raise ValueError("El nuevo monto de mora debe ser mayor o igual a 0.")
        mora_nueva_objetivo = Decimal(monto_nuevo).quantize(Decimal('0.01'))
    else:
        raise ValueError("Tipo de gestión de mora inválido.")

    rol_str = _rol_ejecutor_efectivo(usuario)
    creadas = []

    with transaction.atomic():
        for apto in apartamentos:
            if apto.residencial_id != residencial.id:
                raise ValueError("El apartamento no pertenece al residencial indicado.")

            if GestionMora.objects.filter(apartamento=apto, mes=mes_norm, estado='ACTIVO').exists():
                if tipo == 'AJUSTE':
                    raise ValueError(
                        f"El apartamento {apto.numero} ya tiene una condonación o ajuste activo para {mes_norm.strftime('%m/%Y')}. "
                        f"Reviértelo primero si deseas modificarlo."
                    )
                continue

            factura = Factura.objects.select_for_update().filter(
                residencial=residencial,
                usuario__apartamento=apto,
                tipo='CUOTA',
                fecha_emision__year=mes_norm.year,
                fecha_emision__month=mes_norm.month
            ).order_by('-id').first()

            if tipo == 'AJUSTE' and not factura:
                raise ValueError(
                    f"No existe factura de mantenimiento para el Apto {apto.numero} en {mes_norm.strftime('%m/%Y')}."
                )

            mora_orig = Decimal('0.00')
            excedente = Decimal('0.00')

            if factura:
                mora_orig = factura.mora_acumulada or Decimal('0.00')
                cuota_original = factura.monto - mora_orig
                nuevo_total = cuota_original + mora_nueva_objetivo
                pagado = factura.monto_pagado or Decimal('0.00')

                if pagado > nuevo_total:
                    excedente = pagado - nuevo_total
                    factura.monto_pagado = nuevo_total
                    factura.saldo_pendiente = Decimal('0.00')
                    factura.estado = 'PAGADO'
                    dueno = factura.usuario
                    dueno.saldo_favor_mantenimiento = (dueno.saldo_favor_mantenimiento or Decimal('0.00')) + excedente
                    dueno.save(update_fields=['saldo_favor_mantenimiento'])
                else:
                    factura.saldo_pendiente = nuevo_total - pagado
                    factura.estado = 'PAGADO' if (factura.saldo_pendiente == 0 and pagado > 0) else 'PENDIENTE'

                factura.monto = nuevo_total
                factura.mora_acumulada = mora_nueva_objetivo
                factura.save(update_fields=['monto', 'saldo_pendiente', 'monto_pagado', 'estado', 'mora_acumulada'])

            gestion = GestionMora.objects.create(
                residencial=residencial,
                apartamento=apto,
                factura=factura,
                mes=mes_norm,
                tipo=tipo,
                monto_mora_original=mora_orig,
                monto_mora_nuevo=mora_nueva_objetivo,
                excedente_saldo_favor=excedente,
                motivo=motivo_limpio,
                estado='ACTIVO',
                realizado_por=usuario,
                rol_ejecutor=rol_str
            )
            creadas.append(gestion)

            Bitacora.objects.create(
                residencial=residencial,
                usuario=usuario,
                modulo='FINANZAS/MORAS',
                accion=(
                    f"[{rol_str}] {gestion.get_tipo_display()} de mora en Apto {apto.numero} "
                    f"({mes_norm.strftime('%m/%Y')}): ${mora_orig:,.2f} -> ${mora_nueva_objetivo:,.2f}. "
                    f"Motivo: {motivo_limpio}"
                ),
                nivel='WARNING'
            )

    return creadas


def revertir_gestion_mora(gestion, usuario, motivo_reversion):
    motivo_limpio = (motivo_reversion or '').strip()
    if not motivo_limpio:
        raise ValueError("Debes indicar un motivo para revertir la gestión de mora.")
    if gestion.estado != 'ACTIVO':
        raise ValueError("Esta gestión de mora ya fue revertida.")

    rol_str = _rol_ejecutor_efectivo(usuario)

    with transaction.atomic():
        gestion = GestionMora.objects.select_for_update().get(pk=gestion.pk)
        if gestion.factura:
            factura = Factura.objects.select_for_update().get(pk=gestion.factura.pk)
            cuota_original = factura.monto - (factura.mora_acumulada or Decimal('0.00'))
            total_restaurado = cuota_original + gestion.monto_mora_original

            if gestion.excedente_saldo_favor > 0:
                dueno = factura.usuario
                saldo_disp = dueno.saldo_favor_mantenimiento or Decimal('0.00')
                a_descontar = min(saldo_disp, gestion.excedente_saldo_favor)
                dueno.saldo_favor_mantenimiento = saldo_disp - a_descontar
                dueno.save(update_fields=['saldo_favor_mantenimiento'])
                factura.monto_pagado = (factura.monto_pagado or Decimal('0.00')) + a_descontar

            pagado = factura.monto_pagado or Decimal('0.00')
            factura.monto = total_restaurado
            factura.mora_acumulada = gestion.monto_mora_original
            factura.saldo_pendiente = max(Decimal('0.00'), total_restaurado - pagado)
            factura.estado = 'PAGADO' if factura.saldo_pendiente == 0 else 'PENDIENTE'
            factura.save(update_fields=['monto', 'mora_acumulada', 'saldo_pendiente', 'monto_pagado', 'estado'])

        gestion.estado = 'REVERTIDO'
        gestion.revertido_por = usuario
        gestion.rol_reversion = rol_str
        gestion.fecha_reversion = timezone.now()
        gestion.motivo_reversion = motivo_limpio
        gestion.save(update_fields=['estado', 'revertido_por', 'rol_reversion', 'fecha_reversion', 'motivo_reversion'])

        Bitacora.objects.create(
            residencial=gestion.residencial,
            usuario=usuario,
            modulo='FINANZAS/MORAS',
            accion=(
                f"[{rol_str}] Revirtió {gestion.get_tipo_display()} de mora en Apto {gestion.apartamento.numero} "
                f"({gestion.mes.strftime('%m/%Y')}), restaurando mora a ${gestion.monto_mora_original:,.2f}. "
                f"Motivo: {motivo_limpio}"
            ),
            nivel='WARNING'
        )
    return gestion
