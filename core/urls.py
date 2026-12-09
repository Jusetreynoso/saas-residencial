from django.contrib import admin
from django.urls import path, include
from . import views
from . import views_saas
from . import views_visitas


urlpatterns = [

    path('', views.landing_page, name='landing_page'),
    # Dashboard principal
    path('dashboard/', views.dashboard, name='dashboard'),
    
    # Crear reserva (Residente)
    path('reservar/', views.crear_reserva, name='crear_reserva'),
    
    # Gestionar reserva (Admin - Aprobar/Rechazar)
    path('gestionar-reserva/<int:reserva_id>/<str:accion>/', views.gestionar_reserva, name='gestionar_reserva'),
    
    # Cancelar reserva (Residente - Borrar)
    path('cancelar-reserva/<int:reserva_id>/', views.cancelar_reserva, name='cancelar_reserva'),

    # API Calendario (Datos JSON)
    path('api/eventos/', views.api_eventos, name='api_eventos'),

    # --- ESTA ES LA QUE TE FALTABA (Bloquear Fecha) ---
    path('bloquear-fecha/', views.bloquear_fecha, name='bloquear_fecha'),

    path('facturacion/gas/', views.registrar_lectura_gas, name='registrar_lectura_gas'),
    path('facturacion/gas/eliminar-lectura/<int:lectura_id>/', views.eliminar_lectura_gas, name='eliminar_lectura_gas'),
    path('facturacion/gas/eliminar-factura/<int:factura_id>/', views.eliminar_factura_gas, name='eliminar_factura_gas'),

    path('facturacion/generar-cuotas/', views.generar_cuotas_masivas, name='generar_cuotas_masivas'),
    path('finanzas/aumentos-cuota/', views.programar_aumento_cuota, name='programar_aumento_cuota'),
    path('finanzas/aumentos-cuota/editar/<int:aumento_id>/', views.editar_aumento_cuota, name='editar_aumento_cuota'),
    path('finanzas/aumentos-cuota/cancelar/<int:aumento_id>/', views.cancelar_aumento_cuota, name='cancelar_aumento_cuota'),

    # ... tus otras rutas ...
    path('finanzas/cobros/', views.cuentas_por_cobrar, name='cuentas_por_cobrar'),
    path('finanzas/recordatorios-pago/', views.recordatorios_pago, name='recordatorios_pago'),

    path('finanzas/pagar/<int:factura_id>/', views.registrar_pago, name='registrar_pago'),

    path('finanzas/anular-pago/<int:factura_id>/', views.anular_pago, name='anular_pago'),

    path('finanzas/gastos/nuevo/', views.registrar_gasto, name='registrar_gasto'),

    path('finanzas/reporte/', views.reporte_financiero, name='reporte_financiero'),

    path('avisos/nuevo/', views.crear_aviso, name='crear_aviso'),

    path('avisos/borrar/<int:aviso_id>/', views.borrar_aviso, name='borrar_aviso'),

    path('finanzas/recibo/<int:factura_id>/', views.ver_recibo, name='ver_recibo'),

    path('vecinos/', views.lista_vecinos, name='lista_vecinos'),

    path('vecinos/nuevo/', views.crear_vecino, name='crear_vecino'),

    path('incidencias/nueva/', views.crear_incidencia, name='crear_incidencia'),
    
    path('incidencias/gestion/', views.gestionar_incidencias, name='gestionar_incidencias'),

    path('vecinos/editar/<int:user_id>/', views.editar_vecino, name='editar_vecino'),
    
    path('vecinos/clave/<int:user_id>/', views.cambiar_clave_vecino, name='cambiar_clave_vecino'),

    path('aplicar-moras/', views.aplicar_moras, name='aplicar_moras'),
    path('finanzas/moras/gestion/', views.gestionar_moras, name='gestionar_moras'),
    path('finanzas/moras/revertir/<int:gestion_id>/', views.revertir_gestion_mora_view, name='revertir_gestion_mora'),

    path('registrar-abono/', views.registrar_abono, name='registrar_abono'),

    path('reportar-pago/', views.reportar_pago, name='reportar_pago'),

    path('gestionar-pagos/', views.gestionar_reportes_pago, name='gestionar_reportes_pago'),

    path('balance-general/', views.balance_residencial, name='balance_residencial'),

    path('ingresos-extra/nuevo/', views.registrar_ingreso_extraordinario, name='registrar_ingreso_extraordinario'),

    path('perfil/cambiar-clave/', views.cambiar_mi_clave, name='cambiar_mi_clave'),
    
    path('vecinos/<int:user_id>/cambiar-clave/', views.cambiar_clave_vecino, name='cambiar_clave_vecino'),

    path('reporte-gas-whatsapp/', views.reporte_gas_whatsapp, name='reporte_gas_whatsapp'),

    path('reportes/', views.menu_reportes, name='menu_reportes'),

    path('reportes/mensual/', views.reporte_mensual_dinamico, name='reporte_mensual_dinamico'),
    
    path('reportes/estado-cuenta/', views.reporte_estado_cuenta, name='reporte_estado_cuenta'),

    path('reportes/morosidad/', views.reporte_morosidad, name='reporte_morosidad'),

    path('reportes/matriz-cobros/', views.reporte_matriz_cobros, name='reporte_matriz_cobros'),

    path('reportes/transparencia/', views.reporte_transparencia, name='reporte_transparencia'),

    path('finanzas/categorias/', views.configurar_categorias, name='configurar_categorias'),
    path('finanzas/categorias/toggle/<int:categoria_id>/', views.toggle_categoria, name='toggle_categoria'),

    # RUTA DE LA BITÁCORA DE AUDITORÍA
    path('auditoria/', views.ver_bitacora, name='ver_bitacora'),

    # --- MARKETPLACE (GLOBAL) ---
    path('marketplace/', views.marketplace_list, name='marketplace_list'),
    path('marketplace/nuevo/', views.producto_crear, name='producto_crear'),
    path('marketplace/editar/<int:producto_id>/', views.producto_editar, name='producto_editar'),
    path('marketplace/borrar/<int:producto_id>/', views.producto_borrar, name='producto_borrar'),
    path('marketplace/republicar/<int:producto_id>/', views.producto_republicar, name='producto_republicar'),

    # --- RUTAS DE VISITAS (RESIDENTE) ---
    path('visitas/', views_visitas.mis_visitas, name='mis_visitas'),
    path('visitas/cancelar/<int:visita_id>/', views_visitas.cancelar_visita, name='cancelar_visita'),
    path('visitas/evento/<int:reserva_id>/', views_visitas.gestionar_invitados_reserva, name='gestionar_invitados_reserva'),

    # --- RUTAS DE SEGURIDAD (GARITA) ---
    path('seguridad/dashboard/', views_visitas.dashboard_seguridad, name='dashboard_seguridad'),
    path('seguridad/entrada/<int:visita_id>/', views_visitas.marcar_entrada_visita, name='marcar_entrada_visita'),
    path('seguridad/salida/<int:visita_id>/', views_visitas.marcar_salida_visita, name='marcar_salida_visita'),

    # --- MÓDULO DE RECURSOS HUMANOS Y NÓMINA ---
    path('rrhh/directorio/', views.directorio_personal, name='directorio_personal'),
    path('rrhh/pagar/<int:empleado_id>/', views.procesar_pago_empleado, name='procesar_pago_empleado'),
    path('rrhh/comprobante/<int:pago_id>/', views.comprobante_nomina, name='comprobante_nomina'),
    path('rrhh/editar/<int:empleado_id>/', views.editar_empleado, name='editar_empleado'),
    path('rrhh/baja/<int:empleado_id>/', views.dar_baja_empleado, name='dar_baja_empleado'),
    path('rrhh/reactivar/<int:empleado_id>/', views.reactivar_empleado, name='reactivar_empleado'),
    path('rrhh/eliminar/<int:empleado_id>/', views.eliminar_empleado, name='eliminar_empleado'),
    path('rrhh/historial/<int:empleado_id>/', views.historial_pagos_empleado, name='historial_pagos_empleado'),

    # --- MÓDULO SAAS (SUPERADMIN) ---
    path('saas/dashboard/', views_saas.superadmin_dashboard, name='superadmin_dashboard'),
    path('saas/analitica/', views_saas.reporte_inteligencia, name='reporte_inteligencia'),
    path('saas/trial/<int:residencial_id>/', views_saas.iniciar_trial_saas, name='iniciar_trial_saas'),
    path('saas/planes/', views_saas.gestionar_planes, name='gestionar_planes'),
    path('saas/planes/editar/<int:plan_id>/', views_saas.editar_plan, name='editar_plan'),
    path('saas/cliente/nuevo/', views_saas.crear_cliente_saas, name='crear_cliente_saas'),
    path('saas/cliente/<int:residencial_id>/', views_saas.detalle_cliente, name='detalle_cliente'),
    path('saas/cliente/<int:residencial_id>/estado/<str:nuevo_estado>/', views_saas.cambiar_estado_suscripcion, name='cambiar_estado_suscripcion'),
    path('saas/cliente/<int:residencial_id>/plan/', views_saas.cambiar_plan_suscripcion, name='cambiar_plan_suscripcion'),
    path('saas/cliente/<int:residencial_id>/seguridad/toggle/', views_saas.toggle_modulo_seguridad, name='toggle_modulo_seguridad'),
    path('saas/cliente/<int:residencial_id>/generar-factura/', views_saas.generar_factura_saas_manual, name='generar_factura_saas_manual'),
    path('saas/facturacion/', views_saas.facturacion_b2b, name='facturacion_b2b'),
    path('saas/facturacion/pagar/<int:factura_id>/', views_saas.marcar_factura_saas_pagada, name='marcar_factura_saas_pagada'),
    path('saas/facturacion/anular/<int:factura_id>/', views_saas.anular_factura_saas, name='anular_factura_saas'),
    path('finanzas/mi-suscripcion/', views.mis_facturas_saas, name='mis_facturas_saas'),
    path('amonestaciones/', views.gestionar_amonestaciones, name='gestionar_amonestaciones'),
    path('amonestaciones/anular/<int:amonestacion_id>/', views.anular_amonestacion, name='anular_amonestacion'),
    path('saas/usuarios/', views_saas.directorio_global_usuarios, name='directorio_global_usuarios'),
    path('saas/usuarios/reset-clave/<int:usuario_id>/', views_saas.resetear_clave_superadmin, name='resetear_clave_superadmin'),
]