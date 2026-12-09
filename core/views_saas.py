from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import user_passes_test
from django.contrib import messages
from django.utils import timezone
from datetime import timedelta, datetime
from decimal import Decimal, InvalidOperation
from django.db.models import Sum
from django.db import transaction

from .models import Residencial, SuscripcionResidencial, PlanSuscripcion, Usuario, FacturaSaaS, Bitacora
from .forms import ResidencialOnboardingForm
from .services import AnaliticaSaaSService, generar_factura_saas_para_suscripcion

def is_superadmin(user):
    return user.is_authenticated and (user.is_superuser or user.rol == 'SUPERADMIN')

@user_passes_test(is_superadmin, login_url='/dashboard/')
def superadmin_dashboard(request):

    # 1. KPIs (Métricas principales)
    suscripciones = SuscripcionResidencial.objects.select_related('residencial', 'plan').prefetch_related('servicios_adicionales')
    
    clientes_activos = suscripciones.filter(estado='ACTIVA').count()
    clientes_prueba = suscripciones.filter(estado='PRUEBA').count()
    clientes_suspendidos = suscripciones.filter(estado='SUSPENDIDA').count()
    
    # MRR (Monthly Recurring Revenue) Estimado
    mrr_estimado = sum(sub.calcular_mensualidad() for sub in suscripciones.filter(estado__in=['ACTIVA', 'PRUEBA']))

    # 2. Tabla de Residenciales (Armar la data)
    datos_clientes = []
    for sub in suscripciones:
        datos_clientes.append({
            'suscripcion': sub,
            'residencial': sub.residencial,
            'plan': sub.plan,
            'apartamentos': sub.residencial.apartamentos.count(),
            'usuarios_extra': max(0, sub.residencial.usuario_set.filter(rol__in=['ADMIN_RESIDENCIAL', 'ASISTENTE']).count() - 2),
            'mensualidad': sub.calcular_mensualidad(),
            'dias_restantes': (sub.fecha_vencimiento_licencia - timezone.now().date()).days
        })

    # 3. Residenciales huérfanos (Aún sin suscripción)
    residenciales_sin_suscripcion = Residencial.objects.filter(suscripcion__isnull=True)
    
    # 4. Planes disponibles
    planes = PlanSuscripcion.objects.all()

    context = {
        'clientes_activos': clientes_activos,
        'clientes_prueba': clientes_prueba,
        'clientes_suspendidos': clientes_suspendidos,
        'mrr_estimado': mrr_estimado,
        'datos_clientes': datos_clientes,
        'residenciales_sin_suscripcion': residenciales_sin_suscripcion,
        'planes': planes
    }
    return render(request, 'core/saas/superadmin_dashboard.html', context)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def iniciar_trial_saas(request, residencial_id):
    """Asigna 30 días de prueba gratuitos a un nuevo residencial"""
    residencial = get_object_or_404(Residencial, id=residencial_id)
    plan_base = PlanSuscripcion.objects.filter(activo=True).first() # Asume un plan por defecto
    
    if not plan_base:
        messages.error(request, "No hay ningún Plan de Suscripción activo creado. Crea uno primero.")
        return redirect('superadmin_dashboard')
        
    if not hasattr(residencial, 'suscripcion'):
        SuscripcionResidencial.objects.create(
            residencial=residencial,
            plan=plan_base,
            estado='PRUEBA',
            fecha_vencimiento_licencia=timezone.now().date() + timedelta(days=plan_base.dias_prueba_default)
        )
        messages.success(request, f"Trial de {plan_base.dias_prueba_default} días iniciado para {residencial.nombre}")
    else:
        messages.warning(request, f"El residencial {residencial.nombre} ya tiene una suscripción.")
        
    return redirect('superadmin_dashboard')

@user_passes_test(is_superadmin, login_url='/dashboard/')
def gestionar_planes(request):
    planes = PlanSuscripcion.objects.all()
    if request.method == 'POST':
        nombre = request.POST.get('nombre')
        precio_por_apartamento = request.POST.get('precio_por_apartamento')
        precio_usuario_extra = request.POST.get('precio_usuario_extra')
        dias_prueba = request.POST.get('dias_prueba_default')
        precio_modulo_seguridad = request.POST.get('precio_modulo_seguridad', 0)
        
        if nombre and precio_por_apartamento:
            PlanSuscripcion.objects.create(
                nombre=nombre,
                precio_por_apartamento=precio_por_apartamento,
                precio_usuario_extra=precio_usuario_extra,
                dias_prueba_default=dias_prueba,
                precio_modulo_seguridad=precio_modulo_seguridad
            )
            messages.success(request, f"Plan {nombre} creado correctamente.")
            return redirect('gestionar_planes')

    return render(request, 'core/saas/planes.html', {'planes': planes})

@user_passes_test(is_superadmin, login_url='/dashboard/')
def editar_plan(request, plan_id):
    plan = get_object_or_404(PlanSuscripcion, id=plan_id)
    if request.method == 'POST':
        plan.nombre = request.POST.get('nombre', plan.nombre)
        plan.precio_por_apartamento = request.POST.get('precio_por_apartamento', plan.precio_por_apartamento)
        plan.precio_usuario_extra = request.POST.get('precio_usuario_extra', plan.precio_usuario_extra)
        plan.dias_prueba_default = request.POST.get('dias_prueba_default', plan.dias_prueba_default)
        plan.precio_modulo_seguridad = request.POST.get('precio_modulo_seguridad', plan.precio_modulo_seguridad)
        plan.activo = request.POST.get('activo') == 'on'
        plan.save()
        messages.success(request, f"Plan {plan.nombre} actualizado correctamente.")
        return redirect('gestionar_planes')
        
    return redirect('gestionar_planes')

@user_passes_test(is_superadmin, login_url='/dashboard/')
def detalle_cliente(request, residencial_id):
    residencial = get_object_or_404(Residencial, id=residencial_id)
    
    if not hasattr(residencial, 'suscripcion'):
        messages.warning(request, "Este residencial no tiene suscripción. Iníciale un Trial primero.")
        return redirect('superadmin_dashboard')
        
    sub = residencial.suscripcion
    mensualidad = sub.calcular_mensualidad()
    facturas = residencial.facturas_saas.order_by('-fecha_emision')
    planes_disponibles = PlanSuscripcion.objects.filter(activo=True)
    
    hoy = timezone.now().date()
    context = {
        'residencial': residencial,
        'suscripcion': sub,
        'mensualidad_estimada': mensualidad,
        'facturas': facturas,
        'planes_disponibles': planes_disponibles,
        'periodo_actual': hoy.strftime('%Y-%m'),
        'fecha_vencimiento_default': (hoy + timedelta(days=15)).strftime('%Y-%m-%d'),
    }
    return render(request, 'core/saas/cliente_detalle.html', context)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def cambiar_estado_suscripcion(request, residencial_id, nuevo_estado):
    residencial = get_object_or_404(Residencial, id=residencial_id)
    if hasattr(residencial, 'suscripcion'):
        sub = residencial.suscripcion
        if nuevo_estado in dict(SuscripcionResidencial.ESTADOS).keys():
            sub.estado = nuevo_estado
            sub.save()
            messages.success(request, f"Estado de {residencial.nombre} cambiado a {nuevo_estado}")
    return redirect('detalle_cliente', residencial_id=residencial.id)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def cambiar_plan_suscripcion(request, residencial_id):
    if request.method == 'POST':
        residencial = get_object_or_404(Residencial, id=residencial_id)
        nuevo_plan_id = request.POST.get('nuevo_plan_id')
        nuevo_plan = get_object_or_404(PlanSuscripcion, id=nuevo_plan_id)
        
        if hasattr(residencial, 'suscripcion'):
            sub = residencial.suscripcion
            sub.plan = nuevo_plan
            sub.save()
            messages.success(request, f"El plan de {residencial.nombre} fue actualizado a {nuevo_plan.nombre}.")
            
    return redirect('detalle_cliente', residencial_id=residencial_id)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def facturacion_b2b(request):
    facturas = FacturaSaaS.objects.select_related('residencial').order_by('-fecha_emision')
    total_pendiente = facturas.filter(estado='PENDIENTE').aggregate(Sum('monto'))['monto__sum'] or 0
    total_recaudado = facturas.filter(estado='PAGADA').aggregate(Sum('monto'))['monto__sum'] or 0
    
    context = {
        'facturas': facturas,
        'total_pendiente': total_pendiente,
        'total_recaudado': total_recaudado
    }
    return render(request, 'core/saas/facturacion.html', context)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def crear_cliente_saas(request):
    if request.method == 'POST':
        form = ResidencialOnboardingForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    # 1. Crear el Residencial
                    residencial = form.save()
                    
                    # 2. Obtener el plan seleccionado
                    plan = form.cleaned_data['plan_suscripcion']
                    
                    # 3. Crear la suscripción automáticamente en Trial
                    fecha_inicio = timezone.now().date()
                    fecha_venc = fecha_inicio + timedelta(days=plan.dias_prueba_default)
                    
                    SuscripcionResidencial.objects.create(
                        residencial=residencial,
                        plan=plan,
                        estado='PRUEBA',
                        fecha_vencimiento_licencia=fecha_venc
                    )
                    
                    messages.success(request, f"¡Residencial {residencial.nombre} creado y activado en Trial por {plan.dias_prueba_default} días!")
                    return redirect('detalle_cliente', residencial_id=residencial.id)
            except Exception as e:
                messages.error(request, f"Error al crear el cliente: {str(e)}")
        else:
            messages.error(request, "Por favor corrige los errores del formulario.")
    else:
        form = ResidencialOnboardingForm()
        
    return render(request, 'core/saas/saas_crear_cliente.html', {'form': form})

@user_passes_test(is_superadmin, login_url='/dashboard/')
def reporte_inteligencia(request):
    ingresos_residenciales = AnaliticaSaaSService.obtener_ingresos_globales_residenciales()
    gastos_residenciales = AnaliticaSaaSService.obtener_gastos_globales()
    rentabilidad_saas = AnaliticaSaaSService.obtener_rentabilidad_saas()
    mrr_estimado = AnaliticaSaaSService.obtener_mr_estimado()

    context = {
        'ingresos_residenciales': ingresos_residenciales,
        'gastos_residenciales': gastos_residenciales,
        'rentabilidad_saas': rentabilidad_saas,
        'mrr_estimado': mrr_estimado
    }
    return render(request, 'core/saas/reporte_inteligencia.html', context)

@user_passes_test(is_superadmin, login_url='/dashboard/')
def directorio_global_usuarios(request):
    usuarios = Usuario.objects.all().select_related('residencial', 'apartamento').order_by('residencial__nombre', 'rol')
    
    return render(request, 'core/saas/directorio_global.html', {
        'usuarios': usuarios
    })

@user_passes_test(is_superadmin, login_url='/dashboard/')
def resetear_clave_superadmin(request, usuario_id):
    usuario = get_object_or_404(Usuario, id=usuario_id)
    
    # Resetear la contraseña
    nueva_clave = "Alquilo2026*"
    usuario.set_password(nueva_clave)
    usuario.save()
    
    messages.success(request, f"Contraseña reseteada exitosamente para {usuario.first_name} (@{usuario.username}). La nueva clave es: {nueva_clave}")
    
    return redirect('directorio_global_usuarios')

@user_passes_test(is_superadmin, login_url='/dashboard/')
def toggle_modulo_seguridad(request, residencial_id):
    residencial = get_object_or_404(Residencial, pk=residencial_id)
    residencial.modulo_seguridad_activo = not residencial.modulo_seguridad_activo
    residencial.save()
    
    estado = "Activado" if residencial.modulo_seguridad_activo else "Desactivado"
    messages.success(request, f"Módulo de Seguridad {estado} para {residencial.nombre}.")
    return redirect('detalle_cliente', residencial_id=residencial.id)


@user_passes_test(is_superadmin, login_url='/dashboard/')
def generar_factura_saas_manual(request, residencial_id):
    residencial = get_object_or_404(Residencial, pk=residencial_id)
    if request.method != 'POST':
        return redirect('detalle_cliente', residencial_id=residencial.id)

    if not hasattr(residencial, 'suscripcion'):
        messages.error(request, "Este residencial no tiene una suscripción asignada.")
        return redirect('detalle_cliente', residencial_id=residencial.id)

    sub = residencial.suscripcion
    periodo_raw = (request.POST.get('periodo') or '').strip()
    vencimiento_raw = (request.POST.get('fecha_vencimiento') or '').strip()
    concepto = (request.POST.get('concepto') or '').strip()
    monto_raw = (request.POST.get('monto') or '').strip()

    try:
        periodo = datetime.strptime(periodo_raw, '%Y-%m').date().replace(day=1)
    except ValueError:
        messages.error(request, "Período inválido. Selecciona mes y año válidos.")
        return redirect('detalle_cliente', residencial_id=residencial.id)

    try:
        fecha_vencimiento = datetime.strptime(vencimiento_raw, '%Y-%m-%d').date() if vencimiento_raw else (timezone.now().date() + timedelta(days=15))
    except ValueError:
        messages.error(request, "Fecha de vencimiento inválida.")
        return redirect('detalle_cliente', residencial_id=residencial.id)

    monto = None
    if monto_raw:
        try:
            monto = Decimal(monto_raw)
        except InvalidOperation:
            messages.error(request, "Monto inválido.")
            return redirect('detalle_cliente', residencial_id=residencial.id)

    try:
        factura, created = generar_factura_saas_para_suscripcion(
            suscripcion=sub,
            periodo=periodo,
            fecha_vencimiento=fecha_vencimiento,
            concepto=concepto or None,
            monto=monto,
            usuario_ejecutor=request.user
        )
        if created:
            messages.success(request, f"✅ Factura SaaS #{factura.id} generada por ${factura.monto:,.2f}.")
        else:
            messages.warning(
                request,
                f"⚠️ Ya existe una factura activa/pendiente/pagada (#{factura.id}) para {residencial.nombre} en {periodo.strftime('%m/%Y')}."
            )
    except ValueError as exc:
        messages.error(request, str(exc))

    return redirect('detalle_cliente', residencial_id=residencial.id)


@user_passes_test(is_superadmin, login_url='/dashboard/')
def marcar_factura_saas_pagada(request, factura_id):
    factura = get_object_or_404(FacturaSaaS, pk=factura_id)
    next_url = request.POST.get('next') or 'facturacion_b2b'

    if request.method == 'POST':
        if factura.estado == 'CANCELADA':
            messages.error(request, "No se puede marcar como pagada una factura anulada.")
        elif factura.estado == 'PAGADA':
            messages.info(request, "Esta factura ya estaba marcada como pagada.")
        else:
            with transaction.atomic():
                factura.estado = 'PAGADA'
                factura.fecha_pago = timezone.now().date()
                factura.save(update_fields=['estado', 'fecha_pago'])
                Bitacora.objects.create(
                    residencial=factura.residencial,
                    usuario=request.user,
                    modulo='SAAS',
                    accion=f"Marcó como PAGADA la factura SaaS #{factura.id} ({factura.concepto}) por ${factura.monto:,.2f}.",
                    nivel='INFO'
                )
            messages.success(request, f"✅ Factura SaaS #{factura.id} marcada como PAGADA.")

    if next_url == 'detalle_cliente':
        return redirect('detalle_cliente', residencial_id=factura.residencial.id)
    return redirect('facturacion_b2b')


@user_passes_test(is_superadmin, login_url='/dashboard/')
def anular_factura_saas(request, factura_id):
    factura = get_object_or_404(FacturaSaaS, pk=factura_id)
    next_url = request.POST.get('next') or 'facturacion_b2b'

    if request.method == 'POST':
        if factura.estado == 'PAGADA':
            messages.error(request, "No se puede anular una factura SaaS que ya fue pagada.")
        elif factura.estado == 'CANCELADA':
            messages.info(request, "Esta factura ya se encontraba anulada.")
        else:
            with transaction.atomic():
                factura.estado = 'CANCELADA'
                factura.save(update_fields=['estado'])
                Bitacora.objects.create(
                    residencial=factura.residencial,
                    usuario=request.user,
                    modulo='SAAS',
                    accion=f"Anuló la factura SaaS #{factura.id} ({factura.concepto}) por ${factura.monto:,.2f}.",
                    nivel='WARNING'
                )
            messages.warning(request, f"🚫 Factura SaaS #{factura.id} anulada.")

    if next_url == 'detalle_cliente':
        return redirect('detalle_cliente', residencial_id=factura.residencial.id)
    return redirect('facturacion_b2b')

