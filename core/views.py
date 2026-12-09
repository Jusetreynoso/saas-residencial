from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth import update_session_auth_hash
from django.contrib import messages 
from django.core.exceptions import ValidationError
import json 
from django.core.serializers.json import DjangoJSONEncoder
from django.http import JsonResponse
from django.utils import timezone   
from datetime import datetime, timedelta 
from decimal import Decimal

# --- IMPORTS PARA CORREO (Se mantienen por si activas a futuro) ---
from django.core.mail import send_mail
from django.conf import settings
from django.contrib.auth.forms import SetPasswordForm, PasswordChangeForm 
from .forms import (
    ReservaForm, 
    LecturaGasForm, 
    GastoForm, 
    AvisoForm, 
    RegistroVecinoForm, 
    IncidenciaForm,
    EditarVecinoForm,
    AbonoForm,
    ReportePagoForm,
    IngresoExtraForm,
    ProductoMarketplaceForm,
    EmpleadoForm,
    PagoNominaForm,
    AumentoCuotaForm,
    AmonestacionForm
)

from .models import Residencial, Reserva, Apartamento, Usuario, BloqueoFecha, Factura, LecturaGas, Gasto, Aviso, Incidencia, ReportePago, IngresoExtraordinario, Bitacora, ProductoMarketplace, CategoriaMarketplace, Empleado, PagoNomina, Categoria, AumentoCuotaProgramado, DetalleAumentoCuota, FacturaSaaS, Amonestacion, GestionMora
from django.db import transaction
from django.db.models import Sum, Max, Count, Q, F, Case, When, Value
from django.db.models.functions import TruncMonth, Coalesce
from itertools import chain
from operator import attrgetter

from .services import (
    procesar_pago_fifo, aplicar_aumentos_cuota_pendientes,
    obtener_suspension_activa_apartamento, tiene_gestion_mora_activa,
    aplicar_gestion_mora, revertir_gestion_mora
)


# ---------------------------------------------
# VISTA 1: El Dashboard
# ---------------------------------------------
@login_required
def dashboard(request):
    user = request.user
    context = {}

    # 1. LÓGICA PARA SUPER ADMIN
    if user.is_superuser or user.rol == 'SUPERADMIN':
        return redirect('superadmin_dashboard')
        
    # 1.5 LÓGICA PARA SEGURIDAD
    if user.rol == 'SEGURIDAD':
        return redirect('dashboard_seguridad')
    
    # 2. LÓGICA PARA USUARIOS DEL RESIDENCIAL
    elif user.residencial:
        context['rol'] = user.get_rol_display()
        context['mi_residencial'] = user.residencial
        context['avisos'] = Aviso.objects.filter(residencial=user.residencial).order_by('-fecha_creacion')[:3]
        
        # --- ZONA DE ADMINISTRADOR ---
        if user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
            context['pagos_pendientes_count'] = ReportePago.objects.filter(residencial=user.residencial, estado='PENDIENTE').count()
            context['tickets_pendientes_count'] = Incidencia.objects.filter(residencial=user.residencial, estado='PENDIENTE').count()
            
            # A. Solicitudes Pendientes (Ya lo tenías)
            context['solicitudes_pendientes'] = Reserva.objects.filter(
                residencial=user.residencial, 
                estado='PENDIENTE'
            ).order_by('fecha_solicitud')

            # B. --- NUEVO: Reservas Aprobadas Futuras (Para poder cancelar) ---
            # Buscamos reservas aprobadas desde hoy en adelante
            context['reservas_futuras'] = Reserva.objects.filter(
                residencial=user.residencial,
                estado='APROBADA',
                fecha_solicitud__gte=timezone.now().date()
            ).order_by('fecha_solicitud')

        if user.apartamento:
            context['mi_apartamento'] = user.apartamento
            context['suspension_activa'] = obtener_suspension_activa_apartamento(user.apartamento)
        
        # Reservas PERSONALES (Lo que el usuario ve en "Mis Reservas")
        context['mis_reservas'] = Reserva.objects.filter(usuario=user).order_by('-fecha_solicitud')

        # MÓDULO DE FINANZAS (incluye amonestaciones del apartamento)
        filtro_facturas = Q(usuario=user)
        if user.apartamento:
            filtro_facturas = filtro_facturas | Q(tipo='AMONESTACION', usuario__apartamento=user.apartamento)

        mis_facturas = Factura.objects.filter(filtro_facturas).distinct().order_by('-fecha_emision', '-id')
        context['mis_facturas'] = mis_facturas
        context['total_pendiente'] = Factura.objects.filter(
            filtro_facturas, estado='PENDIENTE'
        ).distinct().aggregate(
            suma=Coalesce(Sum(Coalesce('saldo_pendiente', 'monto')), Decimal('0.00'))
        )['suma']

        # NUEVO: Marketplace items (últimos 3 días)
        hace_3_dias = timezone.now() - timedelta(days=3)
        context['marketplace_nuevos_count'] = ProductoMarketplace.objects.filter(
            estado='ACTIVO', 
            fecha_publicacion__gte=hace_3_dias
        ).exclude(vendedor=user).count()

    else:
        context['mensaje'] = "Usuario sin residencial asignado."

    return render(request, 'core/dashboard.html', context)

# ---------------------------------------------
# VISTA 2: Crear Reserva
# ---------------------------------------------
@login_required
def crear_reserva(request):
    # =========================================================================
    # VALIDACIÓN DE SUSPENSIÓN DE ÁREA SOCIAL (POR APARTAMENTO)
    # =========================================================================
    suspension_hoy = obtener_suspension_activa_apartamento(request.user.apartamento)
    if suspension_hoy:
        messages.error(
            request,
            f"⛔ Tu apartamento está suspendido para reservas de áreas sociales hasta el "
            f"{suspension_hoy.fecha_fin_suspension.strftime('%d/%m/%Y')}."
        )
        return redirect('dashboard')

    # =========================================================================
    # INICIO NUEVA REGLA: BLOQUEO POR MOROSIDAD
    # =========================================================================
    residencial = request.user.residencial
    
    # 1. Verificamos si el Edificio tiene activada la regla "bloquear_morosos"
    # Usamos getattr por seguridad, por si acaso no has corrido migraciones aún
    if getattr(residencial, 'bloquear_morosos', False):
        hoy = timezone.now().date()
        
        # 2. Buscamos si el usuario tiene CUOTAS de mantenimiento vencidas
        deuda_vencida = Factura.objects.filter(
            usuario=request.user,
            residencial=residencial,
            tipo='CUOTA',              # Solo mantenimiento (puedes quitar esta línea si quieres bloquear por Gas también)
            estado='PENDIENTE',        # Que deba dinero
            fecha_vencimiento__lt=hoy  # Que la fecha límite ya pasó
        ).exists()
        
        # 3. Si tiene deuda, lo bloqueamos y mandamos mensaje
        if deuda_vencida:
            messages.error(request, "⛔ Acceso denegado: Tienes cuotas de mantenimiento vencidas. Por favor, regulariza tu deuda para reservar áreas sociales.")
            return redirect('dashboard')
    # =========================================================================
    # FIN NUEVA REGLA (El resto del código sigue igual)
    # =========================================================================

    reservas_ocupadas = Reserva.objects.filter(
        residencial=request.user.residencial,
        estado__in=['PENDIENTE', 'APROBADA']
    ).values_list('fecha_solicitud', flat=True)
    
    fechas_disable = [fecha.strftime("%Y-%m-%d") for fecha in reservas_ocupadas]

    if request.method == 'POST':
        form = ReservaForm(request.user, request.POST)
        if form.is_valid():
            reserva = form.save(commit=False)
            reserva.usuario = request.user
            reserva.residencial = request.user.residencial

            suspension_fecha = obtener_suspension_activa_apartamento(
                request.user.apartamento, fecha=reserva.fecha_solicitud
            )
            if suspension_fecha:
                messages.error(
                    request,
                    f"⛔ Tu apartamento tiene una suspensión de área social vigente para esa fecha "
                    f"(hasta el {suspension_fecha.fecha_fin_suspension.strftime('%d/%m/%Y')})."
                )
                return redirect('dashboard')
            
            try:
                reserva.full_clean() 
                reserva.save()
                messages.success(request, '¡Solicitud enviada correctamente!')
                return redirect('dashboard') 
            
            except ValidationError as e:
                error_msg = e.message_dict.get('__all__', [str(e)])[0]
                messages.error(request, error_msg)
    else:
        form = ReservaForm(request.user)

    return render(request, 'core/reserva_form.html', {
        'form': form,
        'fechas_disable_json': json.dumps(fechas_disable, cls=DjangoJSONEncoder)
    })

@login_required
def gestionar_reserva(request, reserva_id, accion):
    reserva = get_object_or_404(Reserva, pk=reserva_id, residencial=request.user.residencial)
    usuario = reserva.usuario
    
    if accion == 'aprobar':
        reserva.estado = 'APROBADA'
        messages.success(request, f'Reserva aprobada correctamente.')
        
    elif accion == 'rechazar':
        reserva.estado = 'RECHAZADA'
        messages.warning(request, f'Reserva rechazada.')

    reserva.save()
    return redirect('dashboard')


@login_required
def api_eventos(request):
    residencial = request.user.residencial
    
    # 1. Buscamos solo las reservas APROBADAS
    reservas = Reserva.objects.filter(
        residencial=residencial,
        estado='APROBADA'
    )
    
    # 2. Buscamos los bloqueos de fechas
    bloqueos = BloqueoFecha.objects.filter(residencial=residencial)
    
    eventos = []

    # --- PROCESAMIENTO DE RESERVAS ---
    for reserva in reservas:
        # Formateamos la hora para que sea legible (Ej: 02:00 PM - 06:00 PM)
        if reserva.hora_inicio and reserva.hora_fin:
            inicio = reserva.hora_inicio.strftime("%I:%M %p")
            fin = reserva.hora_fin.strftime("%I:%M %p")
            horario = f"({inicio} - {fin})"
        else:
            horario = "(Todo el día)"

        # Decidimos QUÉ mostrar según quién mira el calendario
        if request.user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
            # El ADMIN ve: "B-201 (02:00 PM - 06:00 PM)"
            numero_apto = reserva.usuario.apartamento.numero if (reserva.usuario and reserva.usuario.apartamento) else "Sin Apto"
            titulo = f"📅 {numero_apto} {horario}"
            color = '#0d6efd' # Azul
            
        elif reserva.usuario == request.user:
            # EL DUEÑO ve: "Tu Reserva (02:00 PM - 06:00 PM)"
            titulo = f"✅ Tu Reserva {horario}"
            color = '#198754' # Verde
            
        else:
            # EL VECINO ve: "Reservado (02:00 PM - 06:00 PM)"
            titulo = f"⛔ Reservado {horario}"
            color = '#dc3545' # Rojo

        # Agregamos el evento al calendario
        eventos.append({
            'title': titulo,
            'start': reserva.fecha_solicitud.isoformat(),
            'color': color,
            'allDay': True  # Muestra el bloque completo para indicar que el día ya tiene uso
        })

    # --- PROCESAMIENTO DE BLOQUEOS ---
    for bloqueo in bloqueos:
        eventos.append({
            'title': f"🔒 {bloqueo.motivo}",
            'start': bloqueo.fecha.strftime("%Y-%m-%d"),
            'color': '#212529', # Negro/Gris oscuro
            'allDay': True
        })

    return JsonResponse(eventos, safe=False)

@login_required
def cancelar_reserva(request, reserva_id):
    # 1. Buscamos la reserva
    reserva = get_object_or_404(Reserva, pk=reserva_id, residencial=request.user.residencial)

    # 2. Seguridad: Solo el dueño o el Admin pueden cancelar
    es_admin = request.user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']
    es_dueno = request.user == reserva.usuario

    if not (es_dueno or es_admin):
        messages.error(request, "No tienes permiso para cancelar esta reserva.")
        return redirect('dashboard')

    # Guardamos datos clave antes de borrarla
    fecha_reserva = reserva.fecha_solicitud
    nombre_area = reserva.area_social.nombre
    estado_anterior = reserva.estado
    usuario_reserva = reserva.usuario

    # 3. Lógica de "Aviso al Admin"
    if es_dueno and not es_admin and estado_anterior == 'APROBADA':
        Incidencia.objects.create(
            residencial=request.user.residencial,
            usuario=request.user,
            titulo=f"⚠️ Cancelación Reserva: {nombre_area}",
            descripcion=f"El vecino {usuario_reserva.first_name} {usuario_reserva.last_name} (Apto {usuario_reserva.apartamento.numero}) canceló su reserva aprobada para el día {fecha_reserva}. La fecha ha quedado libre.",
            estado='PENDIENTE'
        )
        msg_extra = " Se ha notificado al administrador."
    else:
        msg_extra = ""

    # ---> 👁️ BITÁCORA: REGISTRO DE CANCELACIÓN <---
    Bitacora.objects.create(
        residencial=request.user.residencial,
        usuario=request.user,
        modulo='RESERVAS',
        accion=f"Canceló/Eliminó la reserva de {usuario_reserva.first_name} en {nombre_area} para el {fecha_reserva}.",
        nivel='WARNING'
    )
    # ----------------------------------------------

    # 4. Borramos la reserva (Liberamos el calendario)
    reserva.delete()

    messages.success(request, f"✅ Reserva para el {fecha_reserva} cancelada y liberada.{msg_extra}")
    return redirect('dashboard')

@login_required
def bloquear_fecha(request):
    if request.method == 'POST' and request.user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        fecha = request.POST.get('fecha_bloqueo')
        motivo = request.POST.get('motivo_bloqueo')
        residencial = request.user.residencial
        
        if fecha and motivo:
            BloqueoFecha.objects.create(
                residencial=residencial,
                fecha=fecha,
                motivo=motivo
            )
            messages.success(request, f'Fecha {fecha} bloqueada correctamente.')
        else:
            messages.error(request, 'Debes indicar fecha y motivo.')
            
    return redirect('dashboard')

# ---------------------------------------------
# VISTA: Registrar Lectura Gas (CORREO DESACTIVADO/SIMULADO)
# ---------------------------------------------
# En core/views.py

@login_required
def registrar_lectura_gas(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        messages.error(request, "No tienes permiso.")
        return redirect('dashboard')

    if request.method == 'POST':
        form = LecturaGasForm(request.user, request.POST)
        if form.is_valid():
            apartamento = form.cleaned_data['apartamento']
            mes_actual = timezone.now().month
            anio_actual = timezone.now().year
            
            # 1. Validar duplicados
            existe = LecturaGas.objects.filter(
                residencial=request.user.residencial,
                apartamento=apartamento,
                fecha_lectura__month=mes_actual,
                fecha_lectura__year=anio_actual
            ).exists()
            
            if existe:
                messages.error(request, f"⚠️ Ya facturaste al apto {apartamento.numero} en este mes.")
            else:
                lectura = form.save(commit=False)
                lectura.residencial = request.user.residencial
                
                # 2. Validar consistencia
                if lectura.lectura_actual < lectura.lectura_anterior:
                    messages.error(request, "⛔ Error: La lectura actual es menor a la anterior.")
                else:
                    lectura.save() 
                    residente = lectura.apartamento.habitantes.first()
                    
                    if residente:
                        consumo = lectura.lectura_actual - lectura.lectura_anterior
                        
                        # 3. Crear Factura
                        nueva_factura = Factura.objects.create(
                            residencial=request.user.residencial,
                            usuario=residente,
                            tipo='GAS',
                            concepto=f"Gas: {lectura.lectura_anterior:.3f} -> {lectura.lectura_actual:.3f} ({consumo:.3f} m3 / {lectura.consumo_galones:.3f} gls)",
                            monto=lectura.total_a_pagar,
                            fecha_vencimiento=timezone.now().date() + timedelta(days=15),
                            estado='PENDIENTE',
                            saldo_pendiente=lectura.total_a_pagar
                        )
                        
                        # 4. LÓGICA AUTOMÁTICA (AHORA SOLO TOCA SALDO DE GAS)
                        msg_extra = ""
                        # CAMBIO IMPORTANTE AQUÍ: Usamos saldo_favor_gas
                        if residente.saldo_favor_gas > 0:
                            if residente.saldo_favor_gas >= nueva_factura.monto:
                                residente.saldo_favor_gas -= nueva_factura.monto
                                nueva_factura.monto_pagado = nueva_factura.monto
                                nueva_factura.saldo_pendiente = 0
                                nueva_factura.estado = 'PAGADO'
                                nueva_factura.fecha_pago = timezone.now().date()
                                msg_extra = " (✅ Pagada con saldo de Gas)"
                            else:
                                abono = residente.saldo_favor_gas
                                residente.saldo_favor_gas = 0 
                                nueva_factura.monto_pagado = abono
                                nueva_factura.saldo_pendiente = nueva_factura.monto - abono
                                msg_extra = f" (💰 Se descontaron ${abono} de su saldo de Gas)"
        
                            residente.save()
                            nueva_factura.save()

                        lectura.factura_generada = nueva_factura
                        lectura.save()
                        messages.success(request, f"✅ Factura generada para {apartamento.numero}: ${lectura.total_a_pagar}{msg_extra}")
                    else:
                        messages.warning(request, f"⚠️ Lectura guardada, pero el apto {apartamento.numero} no tiene dueño asignado.")
                
            return redirect('registrar_lectura_gas')
    else:
        ultima_general = LecturaGas.objects.filter(residencial=request.user.residencial).last()
        precio = ultima_general.precio_galon_mes if ultima_general else 0.00
        form = LecturaGasForm(request.user, initial={'precio_galon_mes': precio})

    # Datos para la tabla y el script
    apartamentos = Apartamento.objects.filter(residencial=request.user.residencial).order_by('numero')
    estado_medidores = []

    for apt in apartamentos:
        ultima = LecturaGas.objects.filter(apartamento=apt).order_by('-fecha_lectura').first()
        datos = {
            'id': apt.id,
            'lectura_id': ultima.id if ultima else None,
            'apto': apt.numero,
            'ultima_fecha': ultima.fecha_lectura if ultima else "---",
            'lectura_anterior': ultima.lectura_anterior if ultima else Decimal('0.000'),
            'lectura_actual': ultima.lectura_actual if ultima else Decimal('0.000'),
            'consumo': (ultima.lectura_actual - ultima.lectura_anterior) if ultima else Decimal('0.000'),
            'galones': ultima.consumo_galones if ultima else Decimal('0.000'),
            'precio': ultima.precio_galon_mes if ultima else Decimal('0.00'),
            'total': ultima.total_a_pagar if ultima else Decimal('0.00'),
        }
        estado_medidores.append(datos)

    return render(request, 'core/registrar_gas.html', {
        'form': form,
        'estado_medidores': estado_medidores
    })

@login_required
def eliminar_lectura_gas(request, lectura_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        messages.error(request, "No tienes permiso para esta acción.")
        return redirect('dashboard')
        
    lectura = get_object_or_404(LecturaGas, id=lectura_id, residencial=request.user.residencial)
    apto_numero = lectura.apartamento.numero
    
    with transaction.atomic():
        if lectura.factura_generada:
            factura = lectura.factura_generada
            if factura.monto_pagado > 0:
                residente = factura.usuario
                residente.saldo_favor_gas += factura.monto_pagado
                residente.save()
            factura.delete()
            
        lectura.delete()
        
        Bitacora.objects.create(
            residencial=request.user.residencial,
            usuario=request.user,
            modulo='FINANZAS/GAS',
            accion=f"Eliminó la lectura de gas y la factura asociada del Apto {apto_numero}.",
            nivel='WARNING'
        )
        
    messages.success(request, f"🗑️ Se eliminó correctamente la lectura de gas del Apto {apto_numero} y su factura asociada.")
    return redirect('registrar_lectura_gas')

@login_required
def eliminar_factura_gas(request, factura_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        messages.error(request, "No tienes permiso para esta acción.")
        return redirect('dashboard')
        
    factura = get_object_or_404(Factura, pk=factura_id, residencial=request.user.residencial, tipo='GAS')
    apto_numero = factura.usuario.apartamento.numero if factura.usuario.apartamento else "S/A"
    
    with transaction.atomic():
        lectura = LecturaGas.objects.filter(factura_generada=factura).first()
        if factura.monto_pagado > 0:
            residente = factura.usuario
            residente.saldo_favor_gas += factura.monto_pagado
            residente.save()
            
        if lectura:
            lectura.delete()
            
        factura.delete()
        
        Bitacora.objects.create(
            residencial=request.user.residencial,
            usuario=request.user,
            modulo='FINANZAS/GAS',
            accion=f"Eliminó la factura de gas '{factura.concepto}' y su lectura asociada del Apto {apto_numero}.",
            nivel='WARNING'
        )
        
    messages.success(request, f"🗑️ Se eliminó correctamente la factura de gas del Apto {apto_numero}.")
    return redirect('cuentas_por_cobrar')

# ---------------------------------------------
# VISTA: Generar Cuotas Masivas (CORREO DESACTIVADO/SIMULADO)
# ---------------------------------------------
# En core/views.py

@login_required
def generar_cuotas_masivas(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    hoy = timezone.now().date()
    mes_actual = hoy.month
    anio_actual = hoy.year
    
    with transaction.atomic():
        aplicar_aumentos_cuota_pendientes(residencial, fecha_referencia=hoy, usuario_ejecutor=request.user)
        apartamentos = Apartamento.objects.filter(residencial=residencial, monto_cuota__gt=0)
        
        contador = 0
        
        for apto in apartamentos:
            dueno = apto.habitantes.first()
            
            if dueno:
                existe = Factura.objects.filter(
                    residencial=residencial,
                    usuario=dueno,
                    tipo='CUOTA',
                    fecha_emision__month=mes_actual,
                    fecha_emision__year=anio_actual
                ).exists()
                
                if not existe:
                    # 1. Creamos la factura normalmente (PENDIENTE por defecto)
                    nueva_factura = Factura.objects.create(
                        residencial=residencial,
                        usuario=dueno,
                        tipo='CUOTA',
                        concepto=f"Mantenimiento {timezone.now().strftime('%B %Y')}",
                        monto=apto.monto_cuota,
                        fecha_emision=hoy,
                        fecha_vencimiento=hoy + timedelta(days=residencial.dias_gracia),
                        estado='PENDIENTE',
                        saldo_pendiente=apto.monto_cuota # Inicialmente debe todo
                    )
                    
                    # 2. LÓGICA AUTOMÁTICA DE SALDO A FAVOR (CORREGIDA: SOLO MANTENIMIENTO)
                    if dueno.saldo_favor_mantenimiento > 0:
                        
                        # CASO A: El saldo cubre toda la factura
                        if dueno.saldo_favor_mantenimiento >= nueva_factura.monto:
                            dueno.saldo_favor_mantenimiento -= nueva_factura.monto
                            nueva_factura.monto_pagado = nueva_factura.monto
                            nueva_factura.saldo_pendiente = 0
                            nueva_factura.estado = 'PAGADO'
                            nueva_factura.fecha_pago = hoy
                            
                        # CASO B: El saldo es menor a la factura (Abono parcial)
                        else:
                            abono = dueno.saldo_favor_mantenimiento
                            dueno.saldo_favor_mantenimiento = 0 # Se gastó todo su saldo de mantenimiento
                            nueva_factura.monto_pagado = abono
                            nueva_factura.saldo_pendiente = nueva_factura.monto - abono
                            # Sigue en estado PENDIENTE, pero con menos deuda
                        
                        # Guardamos los cambios
                        dueno.save()
                        nueva_factura.save()

                    contador += 1

        if contador > 0:
            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='FINANZAS',
                accion=f"Generó manualmente {contador} cuotas de mantenimiento del mes.",
                nivel='INFO'
            )
    
    if contador > 0:
        messages.success(request, f"✅ Se generaron {contador} facturas (aplicando saldos de mantenimiento automáticamente).")
    else:
        messages.info(request, "ℹ️ No se generaron facturas nuevas.")
        
    return redirect('dashboard')

@login_required
def cuentas_por_cobrar(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    deudas = Factura.objects.filter(
        residencial=request.user.residencial,
        estado='PENDIENTE'
    ).order_by('usuario__apartamento__numero')
    
    total_por_cobrar = deudas.aggregate(suma=Coalesce(Sum('monto'), Decimal('0.00')))['suma']

    pagos_recientes = Factura.objects.filter(
        residencial=request.user.residencial,
        estado='PAGADO'
    ).order_by('-fecha_pago', '-id')[:50]

    return render(request, 'core/cuentas_por_cobrar.html', {
        'deudas': deudas,
        'total_por_cobrar': total_por_cobrar,
        'pagos_recientes': pagos_recientes,
        'today': timezone.now().date()
    })

@login_required
def anular_pago(request, factura_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    factura = get_object_or_404(Factura, pk=factura_id, residencial=request.user.residencial)
    
    if factura.estado != 'PAGADO':
        messages.error(request, "Esta factura no está pagada.")
        return redirect('cuentas_por_cobrar')

    monto_anulado = factura.monto_pagado
    
    factura.estado = 'PENDIENTE'
    factura.monto_pagado = 0
    factura.saldo_pendiente = factura.monto
    factura.fecha_pago = None
    factura.save()
    
    vecino = factura.usuario
    numero_apto = vecino.apartamento.numero if vecino.apartamento else "S/A"

    Bitacora.objects.create(
        residencial=request.user.residencial,
        usuario=request.user,
        modulo='FINANZAS',
        accion=f"Anuló el pago de ${monto_anulado} de la factura '{factura.concepto}' del Apto {numero_apto}.",
        nivel='WARNING'
    )
    
    messages.success(request, f"Pago de '{factura.concepto}' anulado correctamente.")
    messages.warning(request, "⚠️ Si este pago generó un 'Saldo a Favor' o se distribuyó en múltiples cuotas, revisa y ajusta el saldo manualmente desde el perfil del residente.")
    
    return redirect('cuentas_por_cobrar')

# En core/views.py

@login_required
def registrar_pago(request, factura_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    factura = get_object_or_404(Factura, pk=factura_id, residencial=request.user.residencial)
    
    if request.method == 'POST':
        monto_recibido = Decimal(request.POST.get('monto_pagado', 0))
        
        if monto_recibido <= 0:
            messages.error(request, "⚠️ El monto debe ser mayor a 0.")
            return redirect('cuentas_por_cobrar')

        # Guardamos datos para la bitácora
        vecino = factura.usuario
        numero_apto = vecino.apartamento.numero if vecino.apartamento else "S/A"
        
        # ---> DELEGAMOS LA LÓGICA AL SERVICIO FIFO <---
        resultado = procesar_pago_fifo(usuario=vecino, monto=monto_recibido, tipo_pago=factura.tipo)
        
        if resultado['sobrante'] > 0:
            messages.success(request, f"✅ Pagado. Se abonaron ${resultado['sobrante']:,.2f} al saldo de {resultado['bolsillo_afectado']} de {vecino.first_name}.")
        else:
            messages.success(request, f"✅ Pago registrado correctamente.")
        
        # ---> 👁️ BITÁCORA: REGISTRO DE COBRO DIRECTO <---
        Bitacora.objects.create(
            residencial=request.user.residencial,
            usuario=request.user,
            modulo='FINANZAS',
            accion=f"Registró un pago/abono manual de ${monto_recibido:,.2f} a las facturas de {vecino.first_name} {vecino.last_name} (Apto {numero_apto}).",
            nivel='INFO'
        )
        # ----------------------------------------------
        
    return redirect('cuentas_por_cobrar')

@login_required
def registrar_gasto(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    if request.method == 'POST':
        form = GastoForm(request.user, request.POST)
        if form.is_valid():
            gasto = form.save(commit=False)
            gasto.residencial = request.user.residencial
            gasto.save()
            messages.success(request, f"📉 Gasto registrado: {gasto.descripcion} - ${gasto.monto}")
            return redirect('registrar_gasto')
    else:
        form = GastoForm(request.user, initial={'fecha_gasto': timezone.now().date()})

    ultimos_gastos = Gasto.objects.filter(residencial=request.user.residencial).order_by('-fecha_gasto')[:10]
    
    mes_actual = timezone.now().month
    total_mes = Gasto.objects.filter(
        residencial=request.user.residencial, 
        fecha_gasto__month=mes_actual
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    return render(request, 'core/registrar_gasto.html', {
        'form': form,
        'ultimos_gastos': ultimos_gastos,
        'total_mes': total_mes
    })


@login_required
def reporte_financiero(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    anio_actual = timezone.now().year
    mes_actual = timezone.now().month

    # 1. TOTALES ANUALES
    ingresos_facturas = Factura.objects.filter(
        residencial=residencial, 
        estado='PAGADO', 
        fecha_pago__year=anio_actual
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    # CORRECCIÓN AQUÍ: Usamos 'Apartamento__residencial' y 'fecha_pago'
    ingresos_extra_anual = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, # <--- CAMBIO CLAVE
        fecha_pago__year=anio_actual
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    total_ingresos = ingresos_facturas + ingresos_extra_anual

    total_gastos = Gasto.objects.filter(
        residencial=residencial, 
        fecha_gasto__year=anio_actual
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    balance = total_ingresos - total_gastos

    # 2. DATOS PARA GRÁFICOS
    ingresos_qs = Factura.objects.filter(
        residencial=residencial,
        estado='PAGADO',
        fecha_pago__year=anio_actual
    ).annotate(mes=TruncMonth('fecha_pago')).values('mes').annotate(total=Sum('monto')).order_by('mes')

    # CORRECCIÓN AQUÍ TAMBIÉN
    ingresos_extra_qs = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, # <--- CAMBIO CLAVE
        fecha_pago__year=anio_actual
    ).annotate(mes=TruncMonth('fecha_pago')).values('mes').annotate(total=Sum('monto')).order_by('mes')

    gastos_qs = Gasto.objects.filter(
        residencial=residencial,
        fecha_gasto__year=anio_actual
    ).annotate(mes=TruncMonth('fecha_gasto')).values('mes').annotate(total=Sum('monto')).order_by('mes')

    datos_por_mes = {}
    
    for i in ingresos_qs:
        mes_str = i['mes'].strftime('%B') 
        if mes_str not in datos_por_mes: datos_por_mes[mes_str] = {'ingreso': 0, 'gasto': 0}
        datos_por_mes[mes_str]['ingreso'] += float(i['total'])

    for ie in ingresos_extra_qs:
        mes_str = ie['mes'].strftime('%B')
        if mes_str not in datos_por_mes: datos_por_mes[mes_str] = {'ingreso': 0, 'gasto': 0}
        datos_por_mes[mes_str]['ingreso'] += float(ie['total'])

    for g in gastos_qs:
        mes_str = g['mes'].strftime('%B')
        if mes_str not in datos_por_mes: datos_por_mes[mes_str] = {'ingreso': 0, 'gasto': 0}
        datos_por_mes[mes_str]['gasto'] = float(g['total'])

    bar_labels = list(datos_por_mes.keys())
    bar_ingresos = [d['ingreso'] for d in datos_por_mes.values()]
    bar_gastos = [d['gasto'] for d in datos_por_mes.values()]

    ingresos_tipo = list(Factura.objects.filter(
        residencial=residencial,
        estado='PAGADO',
        fecha_pago__year=anio_actual
    ).values('tipo').annotate(total=Sum('monto')))

    pie_labels = [item['tipo'] for item in ingresos_tipo]
    pie_data = [float(item['total']) for item in ingresos_tipo]
    
    if ingresos_extra_anual > 0:
        pie_labels.append("Extraordinarios")
        pie_data.append(float(ingresos_extra_anual))

    # 3. DATOS PARA LIBRO DIARIO
    ingresos_historicos = Factura.objects.filter(
        residencial=residencial, 
        estado='PAGADO', 
        fecha_pago__lt=timezone.datetime(anio_actual, mes_actual, 1)
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    # CORRECCIÓN AQUÍ
    ingresos_extra_historicos = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, # <--- CAMBIO CLAVE
        fecha_pago__lt=timezone.datetime(anio_actual, mes_actual, 1)
    ).aggregate(Sum('monto'))['monto__sum'] or 0
    
    gastos_historicos = Gasto.objects.filter(
        residencial=residencial, 
        fecha_gasto__lt=timezone.datetime(anio_actual, mes_actual, 1)
    ).aggregate(Sum('monto'))['monto__sum'] or 0

    saldo_inicial_mes = residencial.saldo_inicial + ingresos_historicos + ingresos_extra_historicos - gastos_historicos
    saldo_acumulado = saldo_inicial_mes 

    mov_ingresos = Factura.objects.filter(
        residencial=residencial, 
        estado='PAGADO', 
        fecha_pago__year=anio_actual, 
        fecha_pago__month=mes_actual
    )

    # CORRECCIÓN AQUÍ
    mov_extras = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, # <--- CAMBIO CLAVE
        fecha_pago__year=anio_actual,
        fecha_pago__month=mes_actual
    )

    mov_gastos = Gasto.objects.filter(
        residencial=residencial, 
        fecha_gasto__year=anio_actual, 
        fecha_gasto__month=mes_actual
    )

    # Normalización para la tabla
    for i in mov_ingresos: 
        i.tipo_mov = 'INGRESO'
        i.fecha_mov = i.fecha_pago
        i.concepto_tabla = i.concepto

    for e in mov_extras:
        e.tipo_mov = 'INGRESO'
        e.fecha_mov = e.fecha_pago
        e.concepto_tabla = f"💰 EXTRA: {e.concepto_detalle}"
        e.monto = e.monto 
        # Como el modelo no tiene 'usuario', usamos el dueño del apartamento si existe
        if e.Apartamento and e.Apartamento.habitantes.exists():
             e.usuario_display = e.Apartamento.habitantes.first().username
        else:
             e.usuario_display = "Externo/Admin"

    for g in mov_gastos: 
        g.tipo_mov = 'GASTO'
        g.fecha_mov = g.fecha_gasto
        g.concepto_tabla = g.descripcion

    lista_movimientos = sorted(
        chain(mov_ingresos, mov_extras, mov_gastos), 
        key=attrgetter('fecha_mov')
    )

    tabla_movimientos = []
    for mov in lista_movimientos:
        if mov.tipo_mov == 'INGRESO':
            saldo_acumulado += mov.monto
        else:
            saldo_acumulado -= mov.monto
        
        # Determinamos qué nombre de usuario mostrar
        if hasattr(mov, 'usuario_display'):
            user_show = mov.usuario_display
        elif hasattr(mov, 'usuario') and mov.usuario:
            user_show = mov.usuario.username
        else:
            user_show = 'Admin'

        tabla_movimientos.append({
            'fecha': mov.fecha_mov,
            'concepto': mov.concepto_tabla,
            'tipo': mov.tipo_mov,
            'monto': mov.monto,
            'saldo': saldo_acumulado,
            'usuario': user_show
        })

    context = {
        'anio': anio_actual,
        'mes_nombre': timezone.now().strftime('%B'),
        'total_ingresos': total_ingresos,
        'total_gastos': total_gastos,
        'balance': balance,
        'bar_labels': json.dumps(bar_labels),
        'bar_ingresos': json.dumps(bar_ingresos),
        'bar_gastos': json.dumps(bar_gastos),
        'pie_labels': json.dumps(pie_labels),
        'pie_data': json.dumps(pie_data),
        'saldo_inicial_banco': residencial.saldo_inicial,
        'saldo_arranque_mes': saldo_inicial_mes,
        'tabla_movimientos': tabla_movimientos,
        'saldo_final_mes': saldo_acumulado
    }

    return render(request, 'core/reporte_financiero.html', context)

@login_required
def crear_aviso(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    if request.method == 'POST':
        form = AvisoForm(request.POST)
        if form.is_valid():
            aviso = form.save(commit=False)
            aviso.residencial = request.user.residencial
            aviso.save()
            messages.success(request, "📢 Aviso publicado correctamente.")
            return redirect('dashboard')
    
    return redirect('dashboard') 

@login_required
def borrar_aviso(request, aviso_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    aviso = get_object_or_404(Aviso, pk=aviso_id, residencial=request.user.residencial)
    aviso.delete()
    messages.success(request, "🗑️ Aviso eliminado.")
    return redirect('dashboard')

@login_required
def ver_recibo(request, factura_id):
    factura = get_object_or_404(Factura, pk=factura_id, residencial=request.user.residencial)

    es_dueno = (factura.usuario == request.user)
    es_admin = (request.user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] and request.user.residencial == factura.residencial)

    if not (es_dueno or es_admin):
        messages.error(request, "No tienes permiso para ver este recibo.")
        return redirect('dashboard')

    if factura.estado != 'PAGADO':
        messages.warning(request, "Esta factura aún no ha sido pagada, no tiene recibo.")
        return redirect('dashboard')

    return render(request, 'core/recibo_print.html', {'factura': factura})




@login_required
def lista_vecinos(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    vecinos = Usuario.objects.filter(residencial=request.user.residencial).order_by('apartamento__numero')
    
    # --- LÓGICA NUEVA: CALCULAR DEUDA POR VECINO ---
    for vecino in vecinos:
        # Buscamos sus facturas pendientes
        deudas = Factura.objects.filter(usuario=vecino, estado='PENDIENTE')
        
        # Sumamos: Si tiene saldo_pendiente usamos eso, si no, usamos el monto total
        total_deuda = sum(
            (f.saldo_pendiente if f.saldo_pendiente is not None else f.monto) 
            for f in deudas
        )
        
        # "Pegamos" este dato temporalmente al vecino para usarlo en el HTML
        vecino.deuda_calculada = total_deuda
    # -----------------------------------------------
    
    return render(request, 'core/lista_vecinos.html', {'vecinos': vecinos})

@login_required
def crear_vecino(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    if request.method == 'POST':
        form = RegistroVecinoForm(request.user, request.POST)
        if form.is_valid():
            # 1. Crear el usuario base
            nuevo_usuario = form.save(commit=False)
            nuevo_usuario.residencial = request.user.residencial 
            nuevo_usuario.rol = form.cleaned_data.get('rol', 'RESIDENTE')
            
            # Guardamos teléfono manualmente
            nuevo_usuario.telefono = form.cleaned_data.get('telefono')
            
            # 2. Asignar Apartamento (Si seleccionó uno)
            apto = form.cleaned_data.get('apartamento')
            if apto:
                nuevo_usuario.apartamento = apto
            
            nuevo_usuario.save()
            messages.success(request, f"✅ Vecino {nuevo_usuario.username} registrado correctamente.")
            return redirect('lista_vecinos')
    else:
        form = RegistroVecinoForm(request.user)


    # ---------------------------------------------------------------
    # LÓGICA INTELIGENTE: PREPARAR DATOS
    # ---------------------------------------------------------------
    apartamentos = Apartamento.objects.filter(residencial=request.user.residencial)
    datos_inteligentes = {}

    print("--- INICIO DIAGNÓSTICO GAS ---") 
    for apt in apartamentos:
        # Buscamos la última lectura registrada
        ultima = LecturaGas.objects.filter(apartamento=apt).order_by('-id').first()
        
        if ultima:
            datos_inteligentes[apt.id] = float(ultima.lectura_actual)
            print(f"✅ Apto {apt.numero} (ID {apt.id}): Última lectura encontrada -> {ultima.lectura_actual}")
        else:
            datos_inteligentes[apt.id] = 0.00
            print(f"⚠️ Apto {apt.numero} (ID {apt.id}): No tiene historial de lecturas.")
    print("------------------------------")

    # Convertimos a JSON
    datos_json = json.dumps(datos_inteligentes, cls=DjangoJSONEncoder)

    return render(request, 'core/crear_vecino_form.html', {'form': form})

# 1. PARA EL VECINO: CREAR REPORTE
@login_required
def crear_incidencia(request):
    if request.method == 'POST':
        form = IncidenciaForm(request.POST, request.FILES)
        if form.is_valid():
            incidencia = form.save(commit=False)
            incidencia.residencial = request.user.residencial
            incidencia.usuario = request.user
            incidencia.save()
            messages.success(request, "🛠️ Reporte enviado. La administración lo revisará pronto.")
            return redirect('dashboard')
    
    return redirect('dashboard')

# 2. PARA EL ADMIN: GESTIONAR REPORTES
@login_required
def gestionar_incidencias(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    # Procesar cambio de estado
    if request.method == 'POST':
        incidencia_id = request.POST.get('incidencia_id')
        nuevo_estado = request.POST.get('nuevo_estado')
        comentario = request.POST.get('comentario')
        
        incidencia = get_object_or_404(Incidencia, pk=incidencia_id, residencial=request.user.residencial)
        incidencia.estado = nuevo_estado
        incidencia.comentario_admin = comentario
        incidencia.save()
        messages.success(request, f"✅ Estado actualizado a: {incidencia.get_estado_display()}")
        return redirect('gestionar_incidencias')

    # Listar incidencias (Pendientes primero)
    incidencias = Incidencia.objects.filter(residencial=request.user.residencial).order_by('estado', '-fecha_creacion')
    
    return render(request, 'core/gestionar_incidencias.html', {'incidencias': incidencias})

# ---------------------------------------------
# NUEVAS VISTAS: EDITAR Y CAMBIAR CLAVE
# ---------------------------------------------
@login_required
def editar_vecino(request, user_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    vecino = get_object_or_404(Usuario, pk=user_id, residencial=request.user.residencial)

    if request.method == 'POST':
        form = EditarVecinoForm(request.user, request.POST, instance=vecino)
        if form.is_valid():
            form.save()
            messages.success(request, f"✅ Datos de {vecino.first_name} actualizados.")
            return redirect('lista_vecinos')
    else:
        form = EditarVecinoForm(request.user, instance=vecino)

    return render(request, 'core/vecino_form_edit.html', {'form': form, 'vecino': vecino})

# En core/views.py

@login_required
def cambiar_clave_vecino(request, user_id):
    # Seguridad: Solo admin puede entrar
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    vecino = get_object_or_404(Usuario, pk=user_id, residencial=request.user.residencial)

    if request.method == 'POST':
        form = SetPasswordForm(vecino, request.POST)
        if form.is_valid():
            # --- CAMBIO: GUARDADO MANUAL "A LA FUERZA" ---
            # En lugar de form.save(), tomamos el dato y lo inyectamos nosotros.
            nueva_clave = form.cleaned_data['new_password1']
            vecino.set_password(nueva_clave)
            vecino.save()
            # ---------------------------------------------
            
            messages.success(request, f"🔑 Contraseña de {vecino.username} cambiada exitosamente.")
            return redirect('lista_vecinos')
    else:
        form = SetPasswordForm(vecino)

    return render(request, 'core/vecino_password_form.html', {'form': form, 'vecino': vecino})


@login_required
def aplicar_moras(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    hoy = timezone.now().date()
    
    porcentaje_str = str(residencial.porcentaje_mora or 0)
    porcentaje = Decimal(porcentaje_str)
    
    if porcentaje <= 0:
        messages.warning(request, "⚠️ No tienes configurado el porcentaje de mora en la configuración del Residencial.")
        return redirect('dashboard')

    # 1. Buscar TODAS las facturas vencidas de Mantenimiento
    facturas_pendientes = Factura.objects.filter(
        residencial=residencial,
        tipo='CUOTA',
        estado='PENDIENTE',
        fecha_vencimiento__lt=hoy
    )
    
    contador_aplicadas = 0
    total_vencidas = facturas_pendientes.count()

    for factura in facturas_pendientes:
        if tiene_gestion_mora_activa(factura.usuario.apartamento, factura.fecha_emision):
            continue

        aplicar = False
        
        # CASO A: Es la primera vez que se le aplica mora
        if factura.fecha_ultima_mora is None:
            aplicar = True
            
        # CASO B: Ya tiene mora, verificamos si YA SE LE COBRÓ ESTE MES
        else:
            # Si estamos en un mes diferente al de su última mora
            if factura.fecha_ultima_mora.month != hoy.month or factura.fecha_ultima_mora.year != hoy.year:
                # Salvaguarda: Que hayan pasado al menos 20 días desde la última vez.
                # Esto evita que un administrador le dé al botón el 31 de marzo y luego el 1 de abril por error.
                dias_pasados = (hoy - factura.fecha_ultima_mora).days
                if dias_pasados >= 20: 
                    aplicar = True

        # --- APLICAMOS EL CASTIGO (Interés Compuesto) ---
        if aplicar:
            # El cálculo se hace sobre el saldo pendiente actual (incluye moras viejas)
            saldo = factura.saldo_pendiente if factura.saldo_pendiente is not None else factura.monto
            recargo = saldo * (porcentaje / Decimal('100'))
            
            factura.monto += recargo
            factura.saldo_pendiente = saldo + recargo
            factura.mora_acumulada = (factura.mora_acumulada or Decimal('0.00')) + recargo
            texto_mora = f" (+{porcentaje}% Mora)"
            concepto_base = (factura.concepto or "")[:75]
            if texto_mora not in (factura.concepto or ""):
                factura.concepto = (concepto_base + texto_mora)[:100]
            else:
                factura.concepto = (factura.concepto or "")[:100]
            factura.fecha_ultima_mora = hoy 
            
            factura.save()
            
            # ---> 👁️ BITÁCORA: REGISTRO DE CASTIGO AUTOMÁTICO <---
            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='FINANZAS/MORAS',
                accion=f"Aplicó mora de ${recargo:,.2f} a la cuota vencida de {factura.usuario.first_name} (Apto {factura.usuario.apartamento.numero if factura.usuario.apartamento else 'S/A'}).",
                nivel='WARNING'
            )
            # ----------------------------------------------------
            
            contador_aplicadas += 1

    # --- MENSAJES DE RESPUESTA ---
    if contador_aplicadas > 0:
        messages.success(request, f"✅ ¡Éxito! Se calculó y aplicó mora a {contador_aplicadas} cuotas vencidas.")
    elif total_vencidas > 0:
        messages.info(request, f"⏳ El sistema detectó {total_vencidas} facturas vencidas, pero ya se les aplicó su mora correspondiente en este mes calendario.")
    else:
        messages.warning(request, "🕵️‍♂️ El sistema NO encontró facturas de mantenimiento vencidas.")

    return redirect('dashboard')

@login_required
def registrar_abono(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    # LÓGICA CUANDO SE ENVÍAN DATOS (POST)
    if request.method == 'POST':
        usuario_id = request.POST.get('usuario')
        monto = Decimal(request.POST.get('monto'))
        concepto = request.POST.get('concepto')
        tipo_pago = request.POST.get('tipo_pago') # 'GAS' o 'MANTENIMIENTO'

        vecino = get_object_or_404(Usuario, pk=usuario_id, residencial=request.user.residencial)
        # ---> DELEGAMOS LA LÓGICA AL SERVICIO FIFO <---
        resultado = procesar_pago_fifo(usuario=vecino, monto=monto, tipo_pago=tipo_pago)

        msg_extra = ""
        if resultado['sobrante'] > 0:
            msg_extra = f"y se abonaron ${resultado['sobrante']} al saldo de {resultado['bolsillo_afectado']}."
        else:
            msg_extra = "cubriendo deuda pendiente."

        messages.success(request, f"✅ Abono registrado a {vecino}. Se pagaron {resultado['facturas_pagadas']} facturas {msg_extra}")
        
        # Si venía del modal de cuentas por cobrar, volvemos allí. Si no, al dashboard.
        if 'next' in request.POST:
             return redirect(request.POST.get('next'))
        return redirect('cuentas_por_cobrar')

    # LÓGICA CUANDO ENTRAS A LA PANTALLA (GET)
    else:
        # Usamos el formulario para facilitar la lista de vecinos
        form = AbonoForm(request.user)
        
    return render(request, 'core/registrar_abono.html', {'form': form})


# 1. VISTA PARA EL VECINO (SUBIR PAGO)
@login_required
def reportar_pago(request):
    if request.method == 'POST':
        form = ReportePagoForm(request.POST, request.FILES)
        if form.is_valid():
            reporte = form.save(commit=False)
            reporte.usuario = request.user
            reporte.residencial = request.user.residencial
            reporte.save()
            messages.success(request, "📸 Comprobante enviado. Espera la confirmación del administrador.")
            return redirect('dashboard')
    else:
        form = ReportePagoForm()
    
    return render(request, 'core/reportar_pago.html', {'form': form})

# 2. VISTA PARA EL ADMIN (GESTIONAR REPORTES)
@login_required
def gestionar_reportes_pago(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    if request.method == 'POST':
        reporte_id = request.POST.get('reporte_id')
        accion = request.POST.get('accion') 
        
        reporte = get_object_or_404(ReportePago, pk=reporte_id, residencial=request.user.residencial)
        
        if reporte.estado == 'PENDIENTE':
            if accion == 'aprobar':
                vecino = reporte.usuario
                monto_disponible = reporte.monto
                tipo_pago = reporte.tipo_pago  # ¿Qué está pagando?

                # ---> DELEGAMOS LA LÓGICA AL SERVICIO FIFO <---
                resultado = procesar_pago_fifo(usuario=vecino, monto=monto_disponible, tipo_pago=tipo_pago)

                msg_extra = ""
                if resultado['sobrante'] > 0:
                    msg_extra = f"y sobraron ${resultado['sobrante']} al saldo de {resultado['bolsillo_afectado']}."
                else:
                    msg_extra = "cubriendo deuda pendiente."

                reporte.estado = 'APROBADO'
                reporte.comentario_admin = f"Pago aplicado a {tipo_pago}. Se pagaron {resultado['facturas_pagadas']} facturas."
                reporte.save()

                # ---> 👁️ BITÁCORA: REGISTRO DE APROBACIÓN <---
                Bitacora.objects.create(
                    residencial=request.user.residencial,
                    usuario=request.user,
                    modulo='FINANZAS',
                    accion=f"Aprobó un pago de ${reporte.monto} reportado por {vecino.first_name} {vecino.last_name}.",
                    nivel='INFO'
                )
                # ----------------------------------------------

                messages.success(request, f"Pago de {vecino.first_name} aplicado exitosamente {msg_extra}")
                
            elif accion == 'rechazar':
                reporte.estado = 'RECHAZADO'
                reporte.save()
                
                # ---> 👁️ BITÁCORA: REGISTRO DE RECHAZO <---
                Bitacora.objects.create(
                    residencial=request.user.residencial,
                    usuario=request.user,
                    modulo='FINANZAS',
                    accion=f"Rechazó un comprobante de pago de ${reporte.monto} enviado por {reporte.usuario.first_name}.",
                    nivel='WARNING'
                )
                # ----------------------------------------------
                
                messages.warning(request, "Reporte de pago rechazado.")
            
            return redirect('gestionar_reportes_pago')

    reportes = ReportePago.objects.filter(residencial=request.user.residencial).order_by('estado', '-fecha_reporte')
    return render(request, 'core/gestionar_reportes.html', {'reportes': reportes})

# 3. VISTA "MATRIZ FINANCIERA" (LO QUE PEDISTE)
@login_required
def balance_residencial(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    apartamentos = Apartamento.objects.filter(residencial=request.user.residencial).order_by('numero')
    
    data_financiera = []
    
    # Acumuladores globales
    total_deuda_global = 0
    total_favor_mant_global = 0  # Nuevo acumulador Mant.
    total_favor_gas_global = 0   # Nuevo acumulador Gas

    for apt in apartamentos:
        dueno = apt.habitantes.first()
        
        deuda = 0
        saldo_mant = 0
        saldo_gas = 0
        nombre_dueno = "--- Sin Asignar ---"
        
        if dueno:
            nombre_dueno = f"{dueno.first_name} {dueno.last_name}"
            
            # --- CORRECCIÓN CLAVE: Leemos los dos bolsillos nuevos ---
            saldo_mant = dueno.saldo_favor_mantenimiento or 0
            saldo_gas = dueno.saldo_favor_gas or 0
            
            # Calculamos deuda real (Sumando saldos pendientes)
            facturas_pendientes = Factura.objects.filter(usuario=dueno, estado='PENDIENTE')
            deuda = sum(f.saldo_pendiente for f in facturas_pendientes)

        # Agregamos los datos desglosados a la lista
        data_financiera.append({
            'apto': apt.numero,
            'dueno': nombre_dueno,
            'deuda': deuda,
            'saldo_mant': saldo_mant, # Columna nueva
            'saldo_gas': saldo_gas,   # Columna nueva
            'estado': 'Moroso' if deuda > 0 else 'Al día'
        })
        
        # Sumamos a los totales globales
        total_deuda_global += deuda
        total_favor_mant_global += saldo_mant
        total_favor_gas_global += saldo_gas

    return render(request, 'core/balance_residencial.html', {
        'data': data_financiera,
        'total_deuda': total_deuda_global,
        'total_mant': total_favor_mant_global, # Pasamos total Mant.
        'total_gas': total_favor_gas_global    # Pasamos total Gas.
    })

@login_required
def registrar_ingreso_extraordinario(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    if request.method == 'POST':
        form = IngresoExtraForm(request.user, request.POST)
        if form.is_valid():
            ingreso = form.save(commit=False)
            # ELIMINAMOS LA LÍNEA: ingreso.residencial = ... (NO EXISTE)
            # El residencial se deduce automáticamente del Apartamento seleccionado
            ingreso.save()
            Bitacora.objects.create(
                residencial=request.user.residencial,
                usuario=request.user,
                modulo='FINANZAS',
                accion=f"Registró ingreso extraordinario de ${ingreso.monto:,.2f} (Apto {ingreso.Apartamento.numero}): {ingreso.concepto_detalle}.",
                nivel='INFO'
            )
            messages.success(request, "¡Ingreso extraordinario registrado con éxito!")
            return redirect('dashboard')
    else:
        form = IngresoExtraForm(request.user)
    
    return render(request, 'core/registrar_ingreso_extra.html', {'form': form})

@login_required
def cambiar_mi_clave(request):
    if request.method == 'POST':
        # PasswordChangeForm requiere el usuario actual y los datos del POST
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            # Esta línea es CLAVE: evita que el usuario cierre sesión al cambiar la clave
            update_session_auth_hash(request, user) 
            messages.success(request, '✅ Tu contraseña ha sido actualizada exitosamente.')
            return redirect('dashboard')
        else:
            messages.error(request, '⚠️ Hubo un error. Revisa los datos ingresados.')
    else:
        form = PasswordChangeForm(request.user)
        
    return render(request, 'core/cambiar_mi_clave.html', {'form': form})

@login_required
def reporte_gas_whatsapp(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    residencial = request.user.residencial
    
    # 1. Obtener la lectura más reciente para saber qué mes estamos reportando
    ultima_lectura_global = LecturaGas.objects.filter(residencial=residencial).order_by('-fecha_lectura').first()
    
    if not ultima_lectura_global:
        messages.warning(request, "⚠️ No hay lecturas de gas registradas para generar el reporte.")
        return redirect('dashboard')
        
    mes_reporte = ultima_lectura_global.fecha_lectura.month
    anio_reporte = ultima_lectura_global.fecha_lectura.year
    precio_galon = ultima_lectura_global.precio_galon_mes
    
    # Nombres de meses en español
    meses = ['', 'ENERO', 'FEBRERO', 'MARZO', 'ABRIL', 'MAYO', 'JUNIO', 'JULIO', 'AGOSTO', 'SEPTIEMBRE', 'OCTUBRE', 'NOVIEMBRE', 'DICIEMBRE']
    nombre_mes = f"{meses[mes_reporte]} {anio_reporte}"
    
    apartamentos = Apartamento.objects.filter(residencial=residencial).order_by('numero')
    
    # 2. Agrupar por edificio (Primera letra del apto, ej: "A" de "A-101")
    datos_por_edificio = {}
    total_general_galones = Decimal('0.000')
    total_general_pagar = Decimal('0.00')
    
    for apt in apartamentos:
        edificio = apt.numero[0] if apt.numero else "Otros"
        if edificio not in datos_por_edificio:
            datos_por_edificio[edificio] = {
                'apartamentos': [],
                'subtotal_galones': Decimal('0.000'),
                'subtotal_pagar': Decimal('0.00')
            }
            
        dueno = apt.habitantes.first()
        
        # Buscar la lectura de este mes para este apto
        lectura_mes = LecturaGas.objects.filter(
            apartamento=apt, 
            fecha_lectura__month=mes_reporte, 
            fecha_lectura__year=anio_reporte
        ).first()
        
        galones = lectura_mes.consumo_galones if lectura_mes else Decimal('0.000')
        costo_mes = lectura_mes.total_a_pagar if lectura_mes else Decimal('0.00')
        factura_mes = lectura_mes.factura_generada if lectura_mes else None
        
        deuda_total_gas = Decimal('0.00')
        saldo_favor_restante = Decimal('0.00')
        descuento_aplicado = Decimal('0.00')
        
        if dueno:
            # Obtener facturas de gas que estén en estado PENDIENTE o PARCIAL
            facturas_gas = Factura.objects.filter(usuario=dueno, tipo='GAS', estado__in=['PENDIENTE', 'PARCIAL'])
            deuda_total_gas = sum((f.saldo_pendiente if f.saldo_pendiente is not None else f.monto) for f in facturas_gas)
            saldo_favor_restante = dueno.saldo_favor_gas or Decimal('0.00')
            
            if factura_mes:
                # El saldo a favor que se aplicó directamente a esta factura al momento de generarse
                descuento_aplicado = factura_mes.monto_pagado or Decimal('0.00')
                
        # Deuda anterior = deuda total menos la parte que pertenece a la factura de este mes
        parte_pendiente_mes = Decimal('0.00')
        if factura_mes and factura_mes.estado in ['PENDIENTE', 'PARCIAL']:
            parte_pendiente_mes = factura_mes.saldo_pendiente if factura_mes.saldo_pendiente is not None else factura_mes.monto
            
        deuda_anterior = deuda_total_gas - parte_pendiente_mes
        if deuda_anterior < 0:
            deuda_anterior = Decimal('0.00')
            
        # Saldo a favor anterior total = saldo a favor restante + descuento ya aplicado a la factura de este mes
        saldo_favor_anterior = saldo_favor_restante + descuento_aplicado
        
        # El balance neto anterior es deuda anterior menos el saldo a favor anterior
        balance_neto = deuda_anterior - saldo_favor_anterior
        
        # El monto final real a pagar por el usuario (incluye deuda de meses anteriores y consumo actual menos saldos a favor)
        a_pagar = deuda_total_gas
        
        if balance_neto < 0:
            # Si el balance es a favor (negativo), se muestra con signo negativo en verde
            balance_txt = f"-${abs(balance_neto):.2f}"
            color_balance = "text-success fw-bold"
        elif balance_neto > 0:
            # Si tiene deuda anterior, se muestra en rojo
            balance_txt = f"${balance_neto:.2f}"
            color_balance = "text-danger fw-bold"
        else:
            balance_txt = "$0.00"
            color_balance = "text-muted"
                
        # Solo lo agregamos al reporte si consumió gas o si debe/tiene saldo a favor anterior
        if galones > 0 or a_pagar > 0 or balance_neto != 0:
            datos_por_edificio[edificio]['apartamentos'].append({
                'numero': apt.numero,
                'galones': galones,
                'balance_txt': balance_txt,
                'color_balance': color_balance,
                'a_pagar': a_pagar
            })
            
            datos_por_edificio[edificio]['subtotal_galones'] += galones
            datos_por_edificio[edificio]['subtotal_pagar'] += a_pagar
            
            total_general_galones += galones
            total_general_pagar += a_pagar

    context = {
        'nombre_mes': nombre_mes,
        'precio_galon': precio_galon,
        'datos_por_edificio': datos_por_edificio,
        'total_general_galones': total_general_galones,
        'total_general_pagar': total_general_pagar,
        'residencial': residencial.nombre.upper()
    }
    
    return render(request, 'core/reporte_gas_whatsapp.html', context)

@login_required
def menu_reportes(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
    
    return render(request, 'core/menu_reportes.html')

@login_required
def reporte_mensual_dinamico(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    
    # 1. Obtener mes y año seleccionados (por defecto el mes actual)
    hoy = timezone.now()
    mes_seleccionado = int(request.GET.get('mes', hoy.month))
    
    # Capturamos el año como texto y le borramos cualquier espacio invisible (\xa0), espacio normal o coma
    anio_raw = str(request.GET.get('anio', hoy.year)).replace('\xa0', '').replace(' ', '').replace(',', '')
    anio_seleccionado = int(anio_raw)

    # --- LÓGICA DE CUADRE DE BANCO (POST) ---
    if request.method == 'POST' and 'cuadrar_banco' in request.POST:
        
        # 🛡️ PROTECCIÓN: Solo TÚ (SuperAdmin) puedes ejecutar esto
        if not request.user.is_superuser:
            messages.error(request, "⛔ Acción denegada. El cuadre de banco es una herramienta de soporte técnico exclusiva del administrador de la plataforma.")
            return redirect(f"{request.path}?mes={mes_seleccionado}&anio={anio_seleccionado}")

        balance_real = Decimal(request.POST.get('balance_real', 0))
        balance_sistema = Decimal(request.POST.get('balance_sistema', 0))
        
        diferencia = balance_real - balance_sistema
        
        if diferencia != 0:
            # Ajustamos el saldo inicial del residencial
            residencial.saldo_inicial += diferencia
            residencial.save()
            
            # ---> 👁️ BITÁCORA: ALERTA CRÍTICA DE ALTERACIÓN DE SALDO <---
            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='SISTEMA/FINANZAS',
                accion=f"FORZÓ CUADRE DE BANCO. Aplicó un ajuste de ${diferencia:,.2f} al saldo base del residencial.",
                nivel='DANGER'
            )
            # ------------------------------------------------------------
            
            if diferencia > 0:
                messages.success(request, f"✅ Banco cuadrado. Se sumaron ${diferencia:,.2f} al sistema.")
            else:
                messages.warning(request, f"✅ Banco cuadrado. Se restaron ${abs(diferencia):,.2f} al sistema.")
        
        return redirect(f"{request.path}?mes={mes_seleccionado}&anio={anio_seleccionado}")
    # ----------------------------------------
    # ----------------------------------------

    # 2. CÁLCULO DE INGRESOS DEL PERIODO
    ingresos_mant = Factura.objects.filter(
        residencial=residencial, tipo='CUOTA', estado='PAGADO', 
        fecha_pago__year=anio_seleccionado, fecha_pago__month=mes_seleccionado
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    ingresos_gas = Factura.objects.filter(
        residencial=residencial, tipo='GAS', estado='PAGADO', 
        fecha_pago__year=anio_seleccionado, fecha_pago__month=mes_seleccionado
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    ingresos_extra = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, 
        fecha_pago__year=anio_seleccionado, fecha_pago__month=mes_seleccionado
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    total_ingresos_periodo = ingresos_mant + ingresos_gas + ingresos_extra

    # 3. CÁLCULO DE GASTOS DEL PERIODO
    gastos_qs = Gasto.objects.filter(
        residencial=residencial, 
        fecha_gasto__year=anio_seleccionado, fecha_gasto__month=mes_seleccionado
    )
    total_gastos_periodo = gastos_qs.aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    balance_del_periodo = total_ingresos_periodo - total_gastos_periodo

    # 4. CÁLCULO DEL BALANCE GLOBAL ESPERADO EN EL BANCO (Hasta este mes)
    import calendar
    ultimo_dia_mes = calendar.monthrange(anio_seleccionado, mes_seleccionado)[1]
    fecha_corte = timezone.datetime(anio_seleccionado, mes_seleccionado, ultimo_dia_mes).date()

    ingresos_historicos = Factura.objects.filter(
        residencial=residencial, estado='PAGADO', fecha_pago__lte=fecha_corte
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    extras_historicos = IngresoExtraordinario.objects.filter(
        Apartamento__residencial=residencial, fecha_pago__lte=fecha_corte
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    gastos_historicos = Gasto.objects.filter(
        residencial=residencial, fecha_gasto__lte=fecha_corte
    ).aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    balance_esperado_banco = residencial.saldo_inicial + ingresos_historicos + extras_historicos - gastos_historicos

    # Preparar listas de meses y años para el formulario
    lista_meses = [{'id': i, 'nombre': timezone.datetime(2000, i, 1).strftime('%B').capitalize()} for i in range(1, 13)]
    lista_anios = range(2024, hoy.year + 2)

    context = {
        'mes_seleccionado': mes_seleccionado,
        'anio_seleccionado': anio_seleccionado,
        'lista_meses': lista_meses,
        'lista_anios': lista_anios,
        
        'ingresos_mant': ingresos_mant,
        'ingresos_gas': ingresos_gas,
        'ingresos_extra': ingresos_extra,
        'total_ingresos_periodo': total_ingresos_periodo,
        
        'gastos_detalle': gastos_qs,
        'total_gastos_periodo': total_gastos_periodo,
        
        'balance_del_periodo': balance_del_periodo,
        'balance_esperado_banco': balance_esperado_banco
    }

    return render(request, 'core/reporte_mensual_dinamico.html', context)

@login_required
def reporte_estado_cuenta(request):
    residencial = request.user.residencial
    
    # Si el usuario es un RESIDENTE, solo puede ver su propio estado de cuenta (seguridad estricta)
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        vecinos = None
        vecino_seleccionado = request.user
        facturas = Factura.objects.filter(usuario=request.user).order_by('-fecha_emision')
        deudas = facturas.filter(estado='PENDIENTE')
        total_deuda = sum((f.saldo_pendiente if f.saldo_pendiente is not None else f.monto) for f in deudas)
    else:
        # Lista de vecinos para el selector del Administrador
        vecinos = Usuario.objects.filter(residencial=residencial).order_by('apartamento__numero')
        
        vecino_seleccionado = None
        facturas = []
        total_deuda = Decimal('0.00')

        # Si el administrador seleccionó un vecino en el formulario
        usuario_id = request.GET.get('usuario_id')
        if usuario_id:
            vecino_seleccionado = get_object_or_404(Usuario, id=usuario_id, residencial=residencial)
            facturas = Factura.objects.filter(usuario=vecino_seleccionado).order_by('-fecha_emision')
            deudas = facturas.filter(estado='PENDIENTE')
            total_deuda = sum((f.saldo_pendiente if f.saldo_pendiente is not None else f.monto) for f in deudas)

    context = {
        'vecinos': vecinos,
        'vecino_seleccionado': vecino_seleccionado,
        'facturas': facturas,
        'total_deuda': total_deuda,
        'hoy': timezone.now().date(),
        'residencial': residencial
    }
    
    return render(request, 'core/reporte_estado_cuenta.html', context)

@login_required
def reporte_morosidad(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    hoy = timezone.now().date()
    hace_30 = hoy - timedelta(days=30)
    hace_60 = hoy - timedelta(days=60)
    hace_90 = hoy - timedelta(days=90)
    
    # 1. ORM Mágico: Expresión para determinar deuda (saldo_pendiente si existe, sino monto)
    deuda_expr = Coalesce('facturas__saldo_pendiente', 'facturas__monto')

    # 2. Consultamos vecinos y anotamos (agrupamos) todas sus deudas directo en Base de Datos
    vecinos_anotados = Usuario.objects.filter(
        residencial=residencial, 
        facturas__estado='PENDIENTE'
    ).annotate(
        deuda_total_calc=Coalesce(Sum(deuda_expr), Decimal('0.00')),
        al_dia_calc=Coalesce(Sum(deuda_expr, filter=Q(facturas__fecha_vencimiento__gte=hoy)), Decimal('0.00')),
        dias_30_calc=Coalesce(Sum(deuda_expr, filter=Q(facturas__fecha_vencimiento__lt=hoy, facturas__fecha_vencimiento__gte=hace_30)), Decimal('0.00')),
        dias_60_calc=Coalesce(Sum(deuda_expr, filter=Q(facturas__fecha_vencimiento__lt=hace_30, facturas__fecha_vencimiento__gte=hace_60)), Decimal('0.00')),
        dias_90_calc=Coalesce(Sum(deuda_expr, filter=Q(facturas__fecha_vencimiento__lt=hace_60, facturas__fecha_vencimiento__gte=hace_90)), Decimal('0.00')),
        mas_90_calc=Coalesce(Sum(deuda_expr, filter=Q(facturas__fecha_vencimiento__lt=hace_90)), Decimal('0.00'))
    ).filter(deuda_total_calc__gt=0).order_by('-deuda_total_calc')

    datos_morosidad = []
    totales_globales = {
        'al_dia': Decimal('0.00'), 'dias_30': Decimal('0.00'), 'dias_60': Decimal('0.00'),
        'dias_90': Decimal('0.00'), 'mas_90': Decimal('0.00'), 'total': Decimal('0.00')
    }

    # 3. Ensamblamos el diccionario en un solo bucle rápido para el frontend
    for v in vecinos_anotados:
        vecino_data = {
            'usuario': v,
            'apto': v.apartamento.numero if v.apartamento else 'S/A',
            'al_dia': v.al_dia_calc,
            'dias_30': v.dias_30_calc,
            'dias_60': v.dias_60_calc,
            'dias_90': v.dias_90_calc,
            'mas_90': v.mas_90_calc,
            'total': v.deuda_total_calc
        }
        datos_morosidad.append(vecino_data)
        
        totales_globales['al_dia'] += v.al_dia_calc
        totales_globales['dias_30'] += v.dias_30_calc
        totales_globales['dias_60'] += v.dias_60_calc
        totales_globales['dias_90'] += v.dias_90_calc
        totales_globales['mas_90'] += v.mas_90_calc
        totales_globales['total'] += v.deuda_total_calc
    
    context = {
        'datos_morosidad': datos_morosidad,
        'totales_globales': totales_globales,
        'hoy': hoy,
        'residencial': residencial
    }
    
    return render(request, 'core/reporte_morosidad.html', context)

@login_required
def reporte_matriz_cobros(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    hoy = timezone.now().date()
    
    anio_raw = str(request.GET.get('anio', hoy.year)).replace('\xa0', '').replace(' ', '').replace(',', '')
    try:
        anio_seleccionado = int(anio_raw)
    except ValueError:
        anio_seleccionado = hoy.year

    apartamentos = Apartamento.objects.filter(residencial=residencial).order_by('numero')
    
    meses_nombres = [
        'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio', 
        'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre'
    ]

    facturas_anio = Factura.objects.filter(
        residencial=residencial,
        fecha_emision__year=anio_seleccionado
    ).select_related('usuario', 'usuario__apartamento')

    matriz_datos = []
    totales_meses = [Decimal('0.00')] * 12
    total_deuda_global = Decimal('0.00')

    for apt in apartamentos:
        meses_apto = []
        total_deuda_apto = Decimal('0.00')

        facturas_apto = facturas_anio.filter(usuario__apartamento=apt)

        for m_idx in range(1, 13):
            facturas_mes = facturas_apto.filter(fecha_emision__month=m_idx)
            
            deuda_mes = Decimal('0.00')
            for f in facturas_mes:
                if f.estado in ['PENDIENTE', 'PARCIAL', 'VENCIDO']:
                    saldo = f.saldo_pendiente if f.saldo_pendiente is not None else f.monto
                    deuda_mes += saldo

            meses_apto.append(deuda_mes)
            total_deuda_apto += deuda_mes
            totales_meses[m_idx - 1] += deuda_mes

        total_deuda_global += total_deuda_apto

        matriz_datos.append({
            'apartamento': apt,
            'numero': apt.numero,
            'meses': meses_apto,
            'total_deuda': total_deuda_apto
        })

    lista_anios = range(2024, hoy.year + 2)

    context = {
        'matriz_datos': matriz_datos,
        'meses_nombres': meses_nombres,
        'totales_meses': totales_meses,
        'total_deuda_global': total_deuda_global,
        'anio_seleccionado': anio_seleccionado,
        'lista_anios': lista_anios,
        'residencial': residencial,
        'hoy': hoy
    }
    
    return render(request, 'core/reporte_matriz_cobros.html', context)

@login_required
def reporte_transparencia(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')

    residencial = request.user.residencial
    hoy = timezone.now()
    mes_seleccionado = int(request.GET.get('mes', hoy.month))
    anio_raw = str(request.GET.get('anio', hoy.year)).replace('\xa0', '').replace(' ', '').replace(',', '')
    anio_seleccionado = int(anio_raw)

    # 1. PROYECCIÓN VS RECAUDACIÓN (Eficiencia de Cobro)
    # Buscamos las cuotas generadas en ESTE mes
    facturas_mes = Factura.objects.filter(
        residencial=residencial,
        tipo='CUOTA',
        fecha_emision__year=anio_seleccionado,
        fecha_emision__month=mes_seleccionado
    )
    
    proyectado = facturas_mes.aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')
    
    # Calculamos cuánto de ese monto facturado ya entró al banco
    recaudado_pendientes = facturas_mes.filter(estado='PENDIENTE').aggregate(
        suma=Coalesce(Sum(F('monto') - Coalesce('saldo_pendiente', 'monto')), Decimal('0.00'))
    )['suma']
    recaudado_pagados = facturas_mes.filter(estado='PAGADO').aggregate(
        suma=Coalesce(Sum('monto'), Decimal('0.00'))
    )['suma']
    recaudado = recaudado_pendientes + recaudado_pagados

    eficiencia = 0
    if proyectado > 0:
        eficiencia = (recaudado / proyectado) * 100

    # 2. GASTOS POR CATEGORÍA
    gastos_mes = Gasto.objects.filter(
        residencial=residencial,
        fecha_gasto__year=anio_seleccionado,
        fecha_gasto__month=mes_seleccionado
    )
    total_gastos = gastos_mes.aggregate(Sum('monto'))['monto__sum'] or Decimal('0.00')

    # Agrupamos los gastos por categoría en la base de datos
    gastos_por_categoria = gastos_mes.values('categoria').annotate(total=Sum('monto')).order_by('-total')
    
    # Preparamos un diccionario con todas las categorías de este residencial en la BD para traducir sus códigos a nombres bonitos
    cat_qs = Categoria.objects.filter(residencial=residencial, tipo='GASTO')
    cat_dict = {c.codigo: c.nombre for c in cat_qs}
    
    # Fusionar con el dict predeterminado de Gasto.CATEGORIAS para compatibilidad con gastos históricos
    for codigo, nombre in Gasto.CATEGORIAS:
        if codigo not in cat_dict:
            cat_dict[codigo] = nombre
    
    # Preparamos las listas para el gráfico de Chart.js
    chart_labels = []
    chart_data = []
    lista_gastos_tabla = []
    
    for g in gastos_por_categoria:
        # Busca el nombre bonito ('Compra de Gas (Camión)') basado en el código ('GAS')
        nombre = cat_dict.get(g['categoria'], g['categoria'])
        total_cat = float(g['total'])
        porcentaje = (total_cat / float(total_gastos) * 100) if total_gastos > 0 else 0
        
        chart_labels.append(nombre)
        chart_data.append(total_cat)
        lista_gastos_tabla.append({
            'nombre': nombre,
            'monto': total_cat,
            'porcentaje': porcentaje
        })

    lista_meses = [{'id': i, 'nombre': timezone.datetime(2000, i, 1).strftime('%B').capitalize()} for i in range(1, 13)]
    lista_anios = range(2024, hoy.year + 2)

    context = {
        'mes_seleccionado': mes_seleccionado,
        'anio_seleccionado': anio_seleccionado,
        'lista_meses': lista_meses,
        'lista_anios': lista_anios,
        
        'proyectado': proyectado,
        'recaudado': float(recaudado),
        'eficiencia': float(eficiencia),
        'faltante': float(proyectado) - float(recaudado),
        
        'total_gastos': total_gastos,
        'lista_gastos_tabla': lista_gastos_tabla,
        'chart_labels': json.dumps(chart_labels),
        'chart_data': json.dumps(chart_data),
        'residencial': residencial
    }
    
    return render(request, 'core/reporte_transparencia.html', context)


def landing_page(request):
    # Si el usuario ya inició sesión y entra a la página principal, 
    # es mejor mandarlo directo a su panel de control.
    if request.user.is_authenticated:
        return redirect('dashboard')
        
    return render(request, 'core/landing.html')


@login_required
def ver_bitacora(request):
    # Opcional: Puedes dejar que el ADMIN_RESIDENCIAL lo vea, o restringirlo SOLO a SUPERADMIN
    # Por ahora dejaremos que el Admin del edificio también vea quién de su equipo hizo qué.
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    # Traemos los últimos 200 movimientos para no sobrecargar la pantalla
    logs = Bitacora.objects.filter(residencial=request.user.residencial).order_by('-fecha')[:200]
    
    return render(request, 'core/bitacora.html', {'logs': logs})

# =========================================================
# MÓDULO MARKETPLACE (GLOBAL)
# =========================================================

@login_required
def marketplace_list(request):
    from django.utils import timezone
    hoy = timezone.now()
    
    # Marketplace global: muestra todos los productos ACTIVOS de todos los residenciales que no han expirado
    productos_activos = ProductoMarketplace.objects.filter(
        estado='ACTIVO', 
        fecha_expiracion__gte=hoy
    ).order_by('-fecha_publicacion')
    
    categorias = CategoriaMarketplace.objects.all()

    # Filtro por categoría opcional
    cat_id = request.GET.get('categoria')
    if cat_id:
        productos_activos = productos_activos.filter(categoria_id=cat_id)
        
    # Anuncios vencidos propios del usuario actual
    productos_vencidos = ProductoMarketplace.objects.filter(
        vendedor=request.user,
        estado='VENCIDO'
    ).order_by('-fecha_publicacion')

    return render(request, 'core/marketplace/marketplace_list.html', {
        'productos': productos_activos,
        'productos_vencidos': productos_vencidos,
        'categorias': categorias,
        'cat_id': cat_id,
        'hoy': hoy,
    })

@login_required
def producto_crear(request):
    if request.method == 'POST':
        form = ProductoMarketplaceForm(request.POST, request.FILES)
        if form.is_valid():
            producto = form.save(commit=False)
            producto.vendedor = request.user
            producto.residencial = request.user.residencial
            producto.save()
            messages.success(request, '🎉 Producto publicado exitosamente en el Marketplace.')
            return redirect('marketplace_list')
    else:
        form = ProductoMarketplaceForm()

    return render(request, 'core/marketplace/producto_form.html', {'form': form, 'accion': 'Publicar'})

@login_required
def producto_editar(request, producto_id):
    producto = get_object_or_404(ProductoMarketplace, pk=producto_id, vendedor=request.user)
    
    if request.method == 'POST':
        form = ProductoMarketplaceForm(request.POST, request.FILES, instance=producto)
        if form.is_valid():
            form.save()
            messages.success(request, '✅ Producto actualizado.')
            return redirect('marketplace_list')
    else:
        form = ProductoMarketplaceForm(instance=producto)

    return render(request, 'core/marketplace/producto_form.html', {'form': form, 'accion': 'Editar'})

@login_required
def producto_borrar(request, producto_id):
    # Se puede eliminar si es el vendedor o un superadmin (o admin del residencial)
    producto = get_object_or_404(ProductoMarketplace, pk=producto_id)
    if producto.vendedor == request.user or request.user.rol in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        producto.delete()
        messages.success(request, '🗑️ Producto eliminado del Marketplace.')
    else:
        messages.error(request, 'No tienes permiso para borrar esto.')
    return redirect('marketplace_list')

@login_required
def producto_republicar(request, producto_id):
    from django.utils import timezone
    from datetime import timedelta
    
    producto = get_object_or_404(ProductoMarketplace, pk=producto_id, vendedor=request.user)
    
    if producto.estado == 'VENCIDO':
        producto.estado = 'ACTIVO'
        producto.fecha_expiracion = timezone.now() + timedelta(days=30)
        # Si queremos que vuelva a aparecer arriba en los listados, actualizamos fecha_publicacion
        producto.fecha_publicacion = timezone.now()
        producto.save()
        messages.success(request, '🚀 Tu anuncio ha sido republicado por 30 días más.')
    else:
        messages.error(request, 'Este anuncio no está vencido.')
        
    return redirect('marketplace_list')

# ---------------------------------------------------------
# MÓDULO DE RECURSOS HUMANOS Y NÓMINA
# ---------------------------------------------------------

def _es_admin_residencial_rrhh(user):
    return user.rol == 'ADMIN_RESIDENCIAL' and user.residencial is not None


@login_required
def directorio_personal(request):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')
        
    residencial = request.user.residencial
    empleados = Empleado.objects.filter(residencial=residencial).prefetch_related('pagos').order_by('-activo', 'nombre_completo')
    
    if request.method == 'POST':
        form = EmpleadoForm(request.POST)
        if form.is_valid():
            empleado = form.save(commit=False)
            empleado.residencial = residencial
            empleado.save()
            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='RRHH',
                accion=f"Registró al empleado {empleado.nombre_completo} ({empleado.get_tipo_contrato_display()}, {empleado.get_cargo_display()}).",
                nivel='INFO'
            )
            messages.success(request, "Empleado registrado correctamente.")
            return redirect('directorio_personal')
        else:
            messages.error(request, "Por favor corrige los errores al registrar el empleado.")
    else:
        form = EmpleadoForm()
        
    return render(request, 'core/rrhh/directorio_personal.html', {
        'empleados': empleados,
        'form': form
    })

@login_required
def procesar_pago_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')
        
    residencial = request.user.residencial
    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=residencial)

    if not empleado.esta_disponible_para_pago():
        messages.error(
            request,
            f"No se puede procesar pago a {empleado.nombre_completo}: está inactivo o su contrato temporal venció."
        )
        return redirect('directorio_personal')
    
    # Pre-cargar el formulario con el periodo actual
    import locale
    try:
        locale.setlocale(locale.LC_TIME, 'es_ES.UTF-8')
    except:
        pass
        
    mes_actual = timezone.now().strftime("%B %Y").capitalize()
    
    if request.method == 'POST':
        form = PagoNominaForm(request.POST)
        if form.is_valid():
            pago = form.save(commit=False)
            pago.empleado = empleado
            
            # CÁLCULO QUINCENAL (50%)
            if pago.tipo_pago == 'QUINCENAL':
                pago.salario_base_pagado = (empleado.salario_base / Decimal('2.00')).quantize(Decimal('0.01'))
            else:
                pago.salario_base_pagado = empleado.salario_base
                
            pago.monto_extra = pago.monto_extra or Decimal('0.00')
            pago.monto_total = pago.salario_base_pagado + pago.monto_extra
            
            try:
                # LA REGLA DE ORO: Doble Asiento Automático usando Transacción
                with transaction.atomic():
                    # 1. Crear el Gasto
                    desc_extra = f" + {pago.concepto_extra}" if pago.monto_extra > 0 and pago.concepto_extra else ""
                    gasto_nomina = Gasto.objects.create(
                        residencial=residencial,
                        descripcion=f"Pago de nómina ({pago.get_tipo_pago_display()}): {empleado.nombre_completo} - {pago.periodo}{desc_extra}",
                        monto=pago.monto_total,
                        fecha_gasto=timezone.now().date(),
                        categoria='NOMINA'
                    )
                    
                    # 2. Vincular y Guardar el Pago
                    pago.gasto_asociado = gasto_nomina
                    pago.save()

                    Bitacora.objects.create(
                        residencial=residencial,
                        usuario=request.user,
                        modulo='RRHH/NOMINA',
                        accion=(
                            f"Procesó pago #{pago.id} ({pago.get_tipo_pago_display()}) a {empleado.nombre_completo} "
                            f"por ${pago.monto_total:,.2f} (Período: {pago.periodo})."
                        ),
                        nivel='INFO'
                    )
                    
                messages.success(request, f"Pago de nómina #{pago.id} para {empleado.nombre_completo} procesado y contabilizado.")
                return redirect('comprobante_nomina', pago_id=pago.id)
                
            except Exception as e:
                messages.error(request, f"Error al procesar el pago: {str(e)}")
        else:
            messages.error(request, "Por favor corrige los errores del formulario de pago.")
    else:
        default_tipo = 'SERVICIO_UNICO' if (empleado.tipo_contrato == 'TEMPORAL' and empleado.pago_unico) else 'MENSUAL'
        form = PagoNominaForm(initial={'periodo': mes_actual, 'tipo_pago': default_tipo})
        
    return render(request, 'core/rrhh/pago_nomina_form.html', {
        'form': form,
        'empleado': empleado
    })

@login_required
def comprobante_nomina(request, pago_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')
        
    pago = get_object_or_404(PagoNomina, pk=pago_id, empleado__residencial=request.user.residencial)
    
    return render(request, 'core/rrhh/comprobante_nomina.html', {
        'pago': pago,
        'residencial': request.user.residencial
    })


@login_required
def editar_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=residencial)

    if request.method == 'POST':
        form = EmpleadoForm(request.POST, instance=empleado)
        if form.is_valid():
            emp = form.save()
            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='RRHH',
                accion=f"Editó datos del empleado {emp.nombre_completo} ({emp.get_tipo_contrato_display()}).",
                nivel='WARNING'
            )
            messages.success(request, f"Datos de {emp.nombre_completo} actualizados.")
            return redirect('directorio_personal')
    else:
        form = EmpleadoForm(instance=empleado)

    return render(request, 'core/rrhh/editar_empleado.html', {
        'form': form,
        'empleado': empleado,
    })


@login_required
def dar_baja_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=residencial)

    if request.method == 'POST':
        motivo_salida = (request.POST.get('motivo_salida') or '').strip()
        fecha_salida_raw = (request.POST.get('fecha_salida') or '').strip()
        if not motivo_salida:
            messages.error(request, "Debes indicar el motivo de salida para dar de baja al empleado.")
            return redirect('directorio_personal')

        try:
            fecha_salida = datetime.strptime(fecha_salida_raw, '%Y-%m-%d').date() if fecha_salida_raw else timezone.now().date()
        except ValueError:
            messages.error(request, "Fecha de salida inválida.")
            return redirect('directorio_personal')

        empleado.activo = False
        empleado.fecha_salida = fecha_salida
        empleado.motivo_salida = motivo_salida
        empleado.save(update_fields=['activo', 'fecha_salida', 'motivo_salida'])

        Bitacora.objects.create(
            residencial=residencial,
            usuario=request.user,
            modulo='RRHH',
            accion=f"Dio de baja a {empleado.nombre_completo} (Salida: {fecha_salida}). Motivo: {motivo_salida}",
            nivel='WARNING'
        )
        messages.warning(request, f"Empleado {empleado.nombre_completo} dado de baja (su historial se conserva).")

    return redirect('directorio_personal')


@login_required
def reactivar_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=residencial)

    if request.method == 'POST':
        empleado.activo = True
        empleado.fecha_salida = None
        empleado.motivo_salida = None
        empleado.save(update_fields=['activo', 'fecha_salida', 'motivo_salida'])

        Bitacora.objects.create(
            residencial=residencial,
            usuario=request.user,
            modulo='RRHH',
            accion=f"Reactivó al empleado {empleado.nombre_completo}.",
            nivel='INFO'
        )
        messages.success(request, f"Empleado {empleado.nombre_completo} reactivado.")

    return redirect('directorio_personal')


@login_required
def eliminar_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=residencial)

    if request.method == 'POST':
        if empleado.pagos.exists():
            messages.error(
                request,
                f"No puedes eliminar a {empleado.nombre_completo} porque ya tiene pagos registrados. Usa 'Dar de baja' para conservar su historial."
            )
            return redirect('directorio_personal')

        nombre = empleado.nombre_completo
        empleado.delete()
        Bitacora.objects.create(
            residencial=residencial,
            usuario=request.user,
            modulo='RRHH',
            accion=f"Eliminó definitivamente al empleado {nombre} (sin pagos registrados).",
            nivel='DANGER'
        )
        messages.success(request, f"Empleado {nombre} eliminado definitivamente.")

    return redirect('directorio_personal')


@login_required
def historial_pagos_empleado(request, empleado_id):
    if not _es_admin_residencial_rrhh(request.user):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    empleado = get_object_or_404(Empleado, pk=empleado_id, residencial=request.user.residencial)
    pagos = empleado.pagos.all().order_by('-fecha_pago', '-id')

    return render(request, 'core/rrhh/historial_pagos.html', {
        'empleado': empleado,
        'pagos': pagos,
    })


import re
import unicodedata

def generar_codigo_categoria(nombre):
    # Normalize, remove accents, keep alphanumeric and spaces
    n = unicodedata.normalize('NFKD', nombre).encode('ascii', 'ignore').decode('utf-8')
    n = re.sub(r'[^a-zA-Z0-9\s]', '', n)
    return '_'.join(n.strip().split()).upper()

@login_required
def configurar_categorias(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    residencial = request.user.residencial
    if not residencial:
        messages.error(request, "No tienes un residencial asignado.")
        return redirect('dashboard')
        
    if request.method == 'POST':
        nombre = request.POST.get('nombre', '').strip()
        tipo = request.POST.get('tipo', '').strip()
        
        if not nombre or tipo not in ['GASTO', 'INGRESO']:
            messages.error(request, "Datos de categoría inválidos.")
        else:
            codigo = generar_codigo_categoria(nombre)
            if not codigo:
                messages.error(request, "Nombre de categoría no es válido.")
            else:
                # Validar si ya existe
                existe = Categoria.objects.filter(
                    residencial=residencial,
                    nombre__iexact=nombre,
                    tipo=tipo
                ).exists()
                
                if existe:
                    messages.warning(request, f"Ya existe una categoría de {tipo.lower()} con ese nombre.")
                else:
                    base_codigo = codigo
                    contador = 1
                    while Categoria.objects.filter(residencial=residencial, codigo=codigo, tipo=tipo).exists():
                        codigo = f"{base_codigo}_{contador}"
                        contador += 1
                        
                    Categoria.objects.create(
                        residencial=residencial,
                        nombre=nombre,
                        codigo=codigo,
                        tipo=tipo,
                        activo=True
                    )
                    messages.success(request, f"Categoría '{nombre}' agregada con éxito.")
                    
                    # Log en Bitácora
                    Bitacora.objects.create(
                        residencial=residencial,
                        usuario=request.user,
                        modulo='FINANZAS',
                        accion=f"Creó la categoría de {tipo.lower()}: '{nombre}' (código: {codigo}).",
                        nivel='INFO'
                    )
                    return redirect('configurar_categorias')
                    
    categorias_gastos = Categoria.objects.filter(residencial=residencial, tipo='GASTO').order_by('nombre')
    categorias_ingresos = Categoria.objects.filter(residencial=residencial, tipo='INGRESO').order_by('nombre')
    
    return render(request, 'core/configurar_categorias.html', {
        'categorias_gastos': categorias_gastos,
        'categorias_ingresos': categorias_ingresos,
    })

@login_required
def toggle_categoria(request, categoria_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN']:
        return redirect('dashboard')
        
    residencial = request.user.residencial
    categoria = get_object_or_404(Categoria, id=categoria_id, residencial=residencial)
    
    categoria.activo = not categoria.activo
    categoria.save()
    
    estado = "activada" if categoria.activo else "desactivada"
    messages.success(request, f"Categoría '{categoria.nombre}' {estado} con éxito.")
    
    # Log en Bitácora
    Bitacora.objects.create(
        residencial=residencial,
        usuario=request.user,
        modulo='FINANZAS',
        accion=f"Cambió el estado de la categoría '{categoria.nombre}' a: {estado.upper()}.",
        nivel='WARNING'
    )
    
    return redirect('configurar_categorias')


# =========================================================
# PROGRAMACIÓN DE AUMENTOS DE CUOTA DE MANTENIMIENTO
# =========================================================

def _sincronizar_detalles_aumento(aumento, apartamentos_seleccionados):
    """Crea o reemplaza los detalles preliminares de un aumento PROGRAMADO."""
    if aumento.alcance == 'TODOS':
        aptos = Apartamento.objects.filter(residencial=aumento.residencial).order_by('numero')
    else:
        aptos = apartamentos_seleccionados.filter(residencial=aumento.residencial).order_by('numero')

    aumento.detalles.all().delete()
    detalles = []
    for apto in aptos:
        detalles.append(DetalleAumentoCuota(
            aumento=aumento,
            apartamento=apto,
            cuota_anterior=apto.monto_cuota,
            cuota_nueva=aumento.calcular_nueva_cuota(apto.monto_cuota),
            estado='PROGRAMADO'
        ))
    if detalles:
        DetalleAumentoCuota.objects.bulk_create(detalles)
    return len(detalles)


@login_required
def programar_aumento_cuota(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial

    if request.method == 'POST':
        form = AumentoCuotaForm(request.user, request.POST)
        if form.is_valid():
            with transaction.atomic():
                aumento = form.save(commit=False)
                aumento.residencial = residencial
                aumento.programado_por = request.user
                aumento.estado = 'PROGRAMADO'
                aumento.save()

                aptos_sel = form.cleaned_data.get('apartamentos')
                total_aptos = _sincronizar_detalles_aumento(aumento, aptos_sel)

                Bitacora.objects.create(
                    residencial=residencial,
                    usuario=request.user,
                    modulo='FINANZAS',
                    accion=(
                        f"Programó aumento de cuota #{aumento.id} para {aumento.mes_vigencia.strftime('%Y-%m')} "
                        f"({aumento.get_alcance_display()}, {aumento.get_tipo_aumento_display()}: {aumento.valor}, "
                        f"{total_aptos} apartamentos)."
                    ),
                    nivel='INFO'
                )
            messages.success(
                request,
                f"✅ Aumento programado para {aumento.mes_vigencia.strftime('%m/%Y')} ({total_aptos} apartamentos). "
                f"Las cuotas actuales no cambiarán hasta ese mes."
            )
            return redirect('programar_aumento_cuota')
    else:
        form = AumentoCuotaForm(request.user)

    aumentos = AumentoCuotaProgramado.objects.filter(
        residencial=residencial
    ).select_related('programado_por').prefetch_related('detalles__apartamento').order_by('-fecha_programacion')

    return render(request, 'core/programar_aumento_cuota.html', {
        'form': form,
        'aumentos': aumentos,
        'editando': None,
    })


@login_required
def editar_aumento_cuota(request, aumento_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    aumento = get_object_or_404(AumentoCuotaProgramado, pk=aumento_id, residencial=residencial)

    if aumento.estado != 'PROGRAMADO':
        messages.error(request, "Solo se pueden editar aumentos en estado PROGRAMADO.")
        return redirect('programar_aumento_cuota')

    if request.method == 'POST':
        form = AumentoCuotaForm(request.user, request.POST, instance=aumento)
        if form.is_valid():
            with transaction.atomic():
                aumento = form.save()
                aptos_sel = form.cleaned_data.get('apartamentos')
                total_aptos = _sincronizar_detalles_aumento(aumento, aptos_sel)

                Bitacora.objects.create(
                    residencial=residencial,
                    usuario=request.user,
                    modulo='FINANZAS',
                    accion=(
                        f"Editó aumento programado #{aumento.id} para {aumento.mes_vigencia.strftime('%Y-%m')} "
                        f"({aumento.get_alcance_display()}, {aumento.get_tipo_aumento_display()}: {aumento.valor}, "
                        f"{total_aptos} apartamentos)."
                    ),
                    nivel='WARNING'
                )
            messages.success(request, f"✏️ Aumento programado #{aumento.id} actualizado correctamente.")
            return redirect('programar_aumento_cuota')
    else:
        aptos_iniciales = Apartamento.objects.filter(
            id__in=aumento.detalles.values_list('apartamento_id', flat=True)
        )
        form = AumentoCuotaForm(request.user, instance=aumento, initial={'apartamentos': aptos_iniciales})

    aumentos = AumentoCuotaProgramado.objects.filter(
        residencial=residencial
    ).select_related('programado_por').prefetch_related('detalles__apartamento').order_by('-fecha_programacion')

    return render(request, 'core/programar_aumento_cuota.html', {
        'form': form,
        'aumentos': aumentos,
        'editando': aumento,
    })


@login_required
def cancelar_aumento_cuota(request, aumento_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    aumento = get_object_or_404(AumentoCuotaProgramado, pk=aumento_id, residencial=residencial)

    if request.method == 'POST':
        if aumento.estado != 'PROGRAMADO':
            messages.error(request, "Solo se pueden cancelar aumentos en estado PROGRAMADO.")
            return redirect('programar_aumento_cuota')

        with transaction.atomic():
            aumento.estado = 'CANCELADO'
            aumento.save(update_fields=['estado'])
            aumento.detalles.filter(estado='PROGRAMADO').update(estado='CANCELADO')

            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='FINANZAS',
                accion=f"Canceló el aumento de cuota programado #{aumento.id} (vigencia {aumento.mes_vigencia.strftime('%Y-%m')}).",
                nivel='WARNING'
            )
        messages.warning(request, f"🚫 Aumento programado #{aumento.id} cancelado.")

    return redirect('programar_aumento_cuota')


@login_required
def mis_facturas_saas(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    facturas = FacturaSaaS.objects.filter(
        residencial=residencial
    ).order_by('-fecha_emision', '-id')
    suscripcion = getattr(residencial, 'suscripcion', None)

    return render(request, 'core/mis_facturas_saas.html', {
        'residencial': residencial,
        'suscripcion': suscripcion,
        'facturas': facturas,
    })


# =========================================================
# MÓDULO DE AMONESTACIONES A APARTAMENTOS
# =========================================================

@login_required
def gestionar_amonestaciones(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial

    if request.method == 'POST':
        form = AmonestacionForm(request.user, request.POST)
        if form.is_valid():
            with transaction.atomic():
                amonestacion = form.save(commit=False)
                amonestacion.residencial = residencial
                amonestacion.creado_por = request.user
                amonestacion.estado = 'ACTIVA'

                if amonestacion.tipo in ['MONETARIA', 'AMBAS']:
                    titular = amonestacion.apartamento.habitantes.first()
                    factura = Factura.objects.create(
                        residencial=residencial,
                        usuario=titular,
                        tipo='AMONESTACION',
                        concepto=f"Amonestación: {amonestacion.motivo[:180]}",
                        monto=amonestacion.monto,
                        fecha_emision=amonestacion.fecha,
                        fecha_vencimiento=amonestacion.fecha,
                        estado='PENDIENTE',
                        saldo_pendiente=amonestacion.monto
                    )
                    amonestacion.factura_generada = factura

                amonestacion.save()

                Bitacora.objects.create(
                    residencial=residencial,
                    usuario=request.user,
                    modulo='FINANZAS/AMONESTACIONES',
                    accion=(
                        f"Registró amonestación #{amonestacion.id} ({amonestacion.get_tipo_display()}) "
                        f"al Apto {amonestacion.apartamento.numero}: {amonestacion.motivo[:100]}"
                    ),
                    nivel='WARNING'
                )

            messages.success(
                request,
                f"✅ Amonestación registrada para el Apto {amonestacion.apartamento.numero}."
            )

            if amonestacion.tipo in ['SUSPENSION', 'AMBAS']:
                reservas_conflicto = Reserva.objects.filter(
                    residencial=residencial,
                    usuario__apartamento=amonestacion.apartamento,
                    estado='APROBADA',
                    fecha_solicitud__range=(
                        amonestacion.fecha_inicio_suspension,
                        amonestacion.fecha_fin_suspension
                    )
                ).select_related('area_social').order_by('fecha_solicitud')

                if reservas_conflicto.exists():
                    detalle_res = ", ".join(
                        f"{r.area_social.nombre} ({r.fecha_solicitud.strftime('%d/%m/%Y')})"
                        for r in reservas_conflicto
                    )
                    messages.warning(
                        request,
                        f"⚠️ Atención: El Apto {amonestacion.apartamento.numero} ya tiene {reservas_conflicto.count()} "
                        f"reserva(s) APROBADA(S) en ese período: {detalle_res}. Decide si deseas cancelarlas desde el Dashboard o el detalle."
                    )

            return redirect('gestionar_amonestaciones')
    else:
        form = AmonestacionForm(request.user)

    amonestaciones = Amonestacion.objects.filter(
        residencial=residencial
    ).select_related(
        'apartamento', 'factura_generada', 'creado_por', 'anulado_por'
    ).order_by('-fecha_creacion')

    for aum in amonestaciones:
        if aum.estado == 'ACTIVA' and aum.tipo in ['SUSPENSION', 'AMBAS'] and aum.fecha_inicio_suspension and aum.fecha_fin_suspension:
            aum.reservas_conflicto = Reserva.objects.filter(
                residencial=residencial,
                usuario__apartamento=aum.apartamento,
                estado='APROBADA',
                fecha_solicitud__range=(aum.fecha_inicio_suspension, aum.fecha_fin_suspension)
            ).select_related('area_social').order_by('fecha_solicitud')
        else:
            aum.reservas_conflicto = []

    return render(request, 'core/gestionar_amonestaciones.html', {
        'form': form,
        'amonestaciones': amonestaciones,
    })


@login_required
def anular_amonestacion(request, amonestacion_id):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    residencial = request.user.residencial
    amonestacion = get_object_or_404(Amonestacion, pk=amonestacion_id, residencial=residencial)

    if request.method == 'POST':
        if amonestacion.estado != 'ACTIVA':
            messages.error(request, "Esta amonestación ya fue anulada.")
            return redirect('gestionar_amonestaciones')

        motivo_anulacion = (request.POST.get('motivo_anulacion') or '').strip()
        if not motivo_anulacion:
            messages.error(request, "Debes indicar un motivo para anular la amonestación.")
            return redirect('gestionar_amonestaciones')

        with transaction.atomic():
            factura = amonestacion.factura_generada
            if factura:
                if factura.estado == 'PENDIENTE' and (factura.monto_pagado or Decimal('0.00')) == Decimal('0.00'):
                    amonestacion.factura_generada = None
                    factura.delete()
                else:
                    messages.warning(
                        request,
                        "ℹ️ La amonestación fue anulada, pero su cargo asociado ya tenía pagos/abonos y se mantuvo en historial contable."
                    )

            amonestacion.estado = 'ANULADA'
            amonestacion.anulado_por = request.user
            amonestacion.fecha_anulacion = timezone.now()
            amonestacion.motivo_anulacion = motivo_anulacion
            amonestacion.save()

            Bitacora.objects.create(
                residencial=residencial,
                usuario=request.user,
                modulo='FINANZAS/AMONESTACIONES',
                accion=(
                    f"Anuló amonestación #{amonestacion.id} del Apto {amonestacion.apartamento.numero}. "
                    f"Motivo: {motivo_anulacion}"
                ),
                nivel='WARNING'
            )

        messages.success(request, f"🚫 Amonestación #{amonestacion.id} anulada correctamente.")

    return redirect('gestionar_amonestaciones')


# =========================================================
# RECORDATORIOS DE PAGO DE MANTENIMIENTO (WHATSAPP / COPIAR)
# =========================================================

MENSAJE_RECORDATORIO_DEFAULT = (
    "Estimado propietario del apartamento {apartamento}: le recordamos que tiene un saldo "
    "pendiente de mantenimiento de RD${monto}. Si ya realizó el pago, favor de reportarlo. Gracias."
)


@login_required
def recordatorios_pago(request):
    if request.user.rol not in ['ADMIN_RESIDENCIAL', 'SUPERADMIN'] or not request.user.residencial:
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    import re
    from urllib.parse import quote

    residencial = request.user.residencial
    apartamentos = Apartamento.objects.filter(residencial=residencial).order_by('numero')

    deudores = []
    for apto in apartamentos:
        deuda_mant = Factura.objects.filter(
            residencial=residencial,
            usuario__apartamento=apto,
            tipo='CUOTA',
            estado__in=['PENDIENTE', 'PARCIAL', 'VENCIDO']
        ).aggregate(
            suma=Coalesce(Sum(Coalesce('saldo_pendiente', 'monto')), Decimal('0.00'))
        )['suma']

        if deuda_mant > 0:
            contacto = apto.habitantes.exclude(telefono__isnull=True).exclude(telefono='').first()
            telefono_raw = contacto.telefono if contacto else ''
            telefono_limpio = re.sub(r'\D', '', telefono_raw)
            deudores.append({
                'apartamento': apto,
                'monto': deuda_mant,
                'monto_str': f"{deuda_mant:,.2f}",
                'telefono': telefono_raw,
                'telefono_wa': telefono_limpio,
            })

    plantilla = MENSAJE_RECORDATORIO_DEFAULT
    seleccionados_ids = [str(d['apartamento'].id) for d in deudores]

    if request.method == 'POST':
        plantilla_post = (request.POST.get('plantilla_mensaje') or '').strip()
        if plantilla_post:
            plantilla = plantilla_post
        seleccionados_post = request.POST.getlist('apartamentos')
        if seleccionados_post:
            seleccionados_ids = seleccionados_post

    recordatorios = []
    for d in deudores:
        if str(d['apartamento'].id) not in seleccionados_ids:
            continue
        try:
            texto = plantilla.format(apartamento=d['apartamento'].numero, monto=d['monto_str'])
        except (KeyError, ValueError, IndexError):
            texto = (
                plantilla
                .replace('{apartamento}', str(d['apartamento'].numero))
                .replace('{monto}', d['monto_str'])
            )

        wa_base = f"https://wa.me/{d['telefono_wa']}" if d['telefono_wa'] else "https://wa.me/"
        wa_url = f"{wa_base}?text={quote(texto)}"
        recordatorios.append({
            **d,
            'mensaje': texto,
            'wa_url': wa_url,
        })

    if request.method == 'POST' and recordatorios:
        Bitacora.objects.create(
            residencial=residencial,
            usuario=request.user,
            modulo='FINANZAS',
            accion=f"Generó {len(recordatorios)} recordatorio(s) de pago de mantenimiento.",
            nivel='INFO'
        )

    return render(request, 'core/recordatorios_pago.html', {
        'deudores': deudores,
        'recordatorios': recordatorios,
        'plantilla_mensaje': plantilla,
        'seleccionados_ids': seleccionados_ids,
    })


# =========================================================
# CONDONACIÓN Y AJUSTE DE MORAS (SUPERADMIN y ADMIN_RESIDENCIAL)
# =========================================================

@login_required
def gestionar_moras(request):
    es_super = request.user.is_superuser or request.user.rol == 'SUPERADMIN'
    es_admin_res = (request.user.rol == 'ADMIN_RESIDENCIAL' and request.user.residencial is not None)

    if not (es_super or es_admin_res):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    from decimal import InvalidOperation

    residenciales_disponibles = Residencial.objects.all().order_by('nombre') if es_super else None

    if es_super:
        res_id = request.POST.get('residencial_id') or request.GET.get('residencial_id')
        if res_id:
            residencial = get_object_or_404(Residencial, pk=res_id)
        else:
            residencial = request.user.residencial or Residencial.objects.first()
    else:
        residencial = request.user.residencial

    if not residencial:
        messages.warning(request, "No hay residenciales registrados.")
        return redirect('dashboard')

    if request.method == 'POST':
        tipo = request.POST.get('tipo')
        alcance = request.POST.get('alcance', 'APARTAMENTO')
        mes_raw = (request.POST.get('mes') or '').strip()
        motivo = (request.POST.get('motivo') or '').strip()
        monto_nuevo_raw = (request.POST.get('monto_nuevo') or '').strip()
        apto_id = request.POST.get('apartamento_id')

        try:
            mes = datetime.strptime(mes_raw, '%Y-%m').date().replace(day=1)
        except ValueError:
            messages.error(request, "Mes inválido. Selecciona un mes válido (YYYY-MM).")
            return redirect(f"{request.path}?residencial_id={residencial.id}" if es_super else request.path)

        if tipo == 'AJUSTE' or alcance == 'APARTAMENTO':
            apto = get_object_or_404(Apartamento, pk=apto_id, residencial=residencial)
            apartamentos = [apto]
        else:
            apartamentos = list(Apartamento.objects.filter(residencial=residencial).order_by('numero'))

        monto_nuevo = None
        if tipo == 'AJUSTE':
            try:
                monto_nuevo = Decimal(monto_nuevo_raw)
            except (InvalidOperation, TypeError):
                messages.error(request, "Monto de mora inválido.")
                return redirect(f"{request.path}?residencial_id={residencial.id}" if es_super else request.path)

        try:
            creadas = aplicar_gestion_mora(
                residencial=residencial,
                apartamentos=apartamentos,
                mes=mes,
                tipo=tipo,
                motivo=motivo,
                usuario=request.user,
                monto_nuevo=monto_nuevo
            )
            if creadas:
                messages.success(
                    request,
                    f"✅ Se aplicó {creadas[0].get_tipo_display()} de mora para {len(creadas)} apartamento(s) en {mes.strftime('%m/%Y')}."
                )
            else:
                messages.info(request, "ℹ️ No se realizaron cambios (los apartamentos seleccionados ya tenían gestión activa para ese mes).")
        except ValueError as exc:
            messages.error(request, str(exc))

        return redirect(f"{request.path}?residencial_id={residencial.id}" if es_super else request.path)

    apartamentos_res = Apartamento.objects.filter(residencial=residencial).order_by('numero')
    facturas_con_mora = Factura.objects.filter(
        residencial=residencial,
        tipo='CUOTA',
        mora_acumulada__gt=0
    ).select_related('usuario__apartamento').order_by('-fecha_emision', 'usuario__apartamento__numero')[:50]

    historial = GestionMora.objects.filter(
        residencial=residencial
    ).select_related(
        'apartamento', 'factura', 'realizado_por', 'revertido_por'
    ).order_by('-fecha_creacion')

    return render(request, 'core/gestionar_moras.html', {
        'es_super': es_super,
        'residenciales_disponibles': residenciales_disponibles,
        'residencial_actual': residencial,
        'apartamentos': apartamentos_res,
        'facturas_con_mora': facturas_con_mora,
        'historial': historial,
        'mes_default': timezone.now().date().strftime('%Y-%m'),
    })


@login_required
def revertir_gestion_mora_view(request, gestion_id):
    es_super = request.user.is_superuser or request.user.rol == 'SUPERADMIN'
    es_admin_res = (request.user.rol == 'ADMIN_RESIDENCIAL' and request.user.residencial is not None)

    if not (es_super or es_admin_res):
        messages.error(request, "Acceso denegado.")
        return redirect('dashboard')

    if es_super:
        gestion = get_object_or_404(GestionMora, pk=gestion_id)
    else:
        gestion = get_object_or_404(GestionMora, pk=gestion_id, residencial=request.user.residencial)

    if request.method == 'POST':
        motivo_reversion = (request.POST.get('motivo_reversion') or '').strip()
        try:
            revertir_gestion_mora(gestion, request.user, motivo_reversion)
            messages.warning(request, f"↩️ Gestión de mora #{gestion.id} revertida correctamente.")
        except ValueError as exc:
            messages.error(request, str(exc))

    if es_super:
        return redirect(f"/finanzas/moras/gestion/?residencial_id={gestion.residencial_id}")
    return redirect('gestionar_moras')