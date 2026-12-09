from django.db import models
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal # <--- IMPORTANTE: Necesario para cálculos financieros

# ---------------------------------------------------------
# 1. Nivel Jerárquico (Multi-tenancy)
# ---------------------------------------------------------

class Residencial(models.Model):
    nombre = models.CharField(max_length=100)
    direccion = models.TextField()
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    permite_reservas = models.BooleanField(default=True)

    # Reglas configurables
    dias_minimos_anticipacion = models.IntegerField(default=7, help_text="Días mínimos antes de la reserva")
    dias_maximos_anticipacion = models.IntegerField(default=30, help_text="Días máximos de futuro permitidos")
    duracion_maxima_horas = models.IntegerField(default=5, help_text="Horas máximas permitidas por evento")

    # --- CONFIGURACIÓN FINANCIERA ---
    # Día del mes que se genera la factura (ej: día 1)
    dia_corte = models.IntegerField(default=1, help_text="Día del mes para generar cuotas")
    # Cuántos días tienen para pagar antes de mora (ej: 15 días)
    dias_gracia = models.IntegerField(default=15, help_text="Días después del corte para pagar sin mora")
    # Porcentaje de recargo (ej: 5.00%)
    porcentaje_mora = models.DecimalField(max_digits=5, decimal_places=2, default=5.00, help_text="% de Recargo por mora")

    saldo_inicial = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, help_text="Dinero en banco antes de usar el sistema")

    # --- NUEVO CAMPO AGREGADO (SIN ROMPER NADA) ---
    bloquear_morosos = models.BooleanField(
        default=False, 
        verbose_name="Bloquear reservas a morosos",
        help_text="Si se activa, los usuarios con cuotas vencidas no podrán crear reservas."
    )

    # --- MÓDULO DE SEGURIDAD ---
    modulo_seguridad_activo = models.BooleanField(default=False, help_text="Activa el control de visitas y garita virtual")

    def __str__(self):
        return self.nombre

class Apartamento(models.Model):
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='apartamentos')
    numero = models.CharField(max_length=10, help_text="Ej: C-102")
    piso = models.CharField(max_length=10, blank=True)

    # --- NUEVO: CUOTA PERSONALIZADA POR APARTAMENTO ---
    # Cada apto puede pagar diferente (por metros cuadrados o reglamento)
    monto_cuota = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Cuota mensual de mantenimiento")
    
    class Meta:
        unique_together = ('residencial', 'numero') 

    def __str__(self):
        return f"{self.numero} - {self.residencial.nombre}"

# ---------------------------------------------------------
# 2. Usuario Personalizado
# ---------------------------------------------------------

class Usuario(AbstractUser):
    ROLES = (
        ('SUPERADMIN', 'Super Administrador (Todo el sistema)'),
        ('ADMIN_RESIDENCIAL', 'Administrador de Residencial'),
        ('ASISTENTE', 'Asistente Administrativo'),
        ('SEGURIDAD', 'Personal de Seguridad / Recepción'),
        ('RESIDENTE', 'Residente'),
    )
    
    rol = models.CharField(max_length=20, choices=ROLES, default='RESIDENTE')
    telefono = models.CharField(max_length=20, blank=True, null=True, help_text="+1809xxxxxxx")
    
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, null=True, blank=True)
    apartamento = models.ForeignKey(Apartamento, on_delete=models.SET_NULL, null=True, blank=True, related_name='habitantes')

    saldo_favor_mantenimiento = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    saldo_favor_gas = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

    @property
    def saldo_total(self):
        return self.saldo_favor_mantenimiento + self.saldo_favor_gas

    def __str__(self):
        return f"{self.username} ({self.get_rol_display()})"

# ---------------------------------------------------------
# 3. Nivel Social (Reservas)
# ---------------------------------------------------------

class AreaSocial(models.Model):
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    nombre = models.CharField(max_length=50, help_text="Ej: Gazebo, Piscina")
    capacidad = models.IntegerField(default=10)

    def __str__(self):
        return f"{self.nombre} ({self.residencial.nombre})"

class Reserva(models.Model):
    ESTADOS = (
        ('PENDIENTE', 'Pendiente'),
        ('APROBADA', 'Aprobada'),
        ('RECHAZADA', 'Rechazada'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE)
    area_social = models.ForeignKey(AreaSocial, on_delete=models.CASCADE)
    
    fecha_solicitud = models.DateField()
    hora_inicio = models.TimeField(null=True) 
    hora_fin = models.TimeField(null=True)    

    fecha_creacion = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(max_length=10, choices=ESTADOS, default='PENDIENTE')
    motivo_rechazo = models.TextField(blank=True, null=True)

    def clean(self):
        try:
            self.usuario
        except:
            return 

        # 1. Una reserva al mes por apto
        if self.usuario.apartamento:
            mes = self.fecha_solicitud.month
            year = self.fecha_solicitud.year
            
            reservas_mes = Reserva.objects.filter(
                residencial=self.residencial,
                usuario__apartamento=self.usuario.apartamento,
                fecha_solicitud__month=mes,
                fecha_solicitud__year=year
            ).exclude(pk=self.pk).exclude(estado='RECHAZADA')

            if reservas_mes.exists():
                raise ValidationError("Tu apartamento ya tiene una solicitud activa para este mes.")

        # 2. Área ocupada
        coincidencias = Reserva.objects.filter(
            residencial=self.residencial,
            area_social=self.area_social,
            fecha_solicitud=self.fecha_solicitud
        ).exclude(pk=self.pk).exclude(estado='RECHAZADA')

        if coincidencias.exists():
            raise ValidationError(f"El área {self.area_social.nombre} ya está reservada para esa fecha.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Reserva {self.area_social} - {self.fecha_solicitud}"

# ---------------------------------------------------------
# 4. Bloqueos de Calendario
# ---------------------------------------------------------
class BloqueoFecha(models.Model):
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    fecha = models.DateField()
    motivo = models.CharField(max_length=100, help_text="Ej: Mantenimiento Piscina")
    
    class Meta:
        unique_together = ('residencial', 'fecha')

    def __str__(self):
        return f"Bloqueo: {self.fecha} - {self.motivo}"

# ---------------------------------------------------------
# 5. Módulo de Finanzas (GASTOS, FACTURAS, GAS)
# ---------------------------------------------------------

class Gasto(models.Model):
    CATEGORIAS = (
        ('COMPRAS_GAS', 'Compras Gas (Camión)'),
        ('COMPRAS_GENERALES', 'Compras Generales (Insumos, limpieza, etc.)'),
        ('SERV_ELECTRICIDAD', 'Servicios: Electricidad'),
        ('SERV_AGUA', 'Servicios: Agua'),
        ('SERV_INTERNET', 'Servicios: Teléfono e Internet'),
        ('SERV_AYUNTAMIENTO', 'Servicios: Ayuntamiento (Recogida de basura/tasas)'),
        ('MANT_GENERAL', 'Mantenimiento y Reparaciones Generales'),
        ('MANT_PISCINA', 'Mantenimiento de Piscina'),
        ('MANT_ASCENSORES', 'Mantenimiento de Ascensores'),
        ('JARDINERIA', 'Jardinería y Áreas Verdes'),
        ('FUMIGACION', 'Fumigación y Control de Plagas'),
        ('NOMINA', 'Nómina y Personal (Conserjes, seguridad, etc.)'),
        ('HONORARIOS_PROF', 'Honorarios Profesionales (Contables, legales)'),
        ('SEGUROS', 'Seguros (Pólizas del edificio)'),
        ('IMPUESTOS', 'Impuestos'),
        ('DONACIONES', 'Donaciones'),
        ('IMPREVISTOS', 'Imprevistos y Caja Chica'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    descripcion = models.CharField(max_length=200, help_text="Ej: Carga de Gas Enero")
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    fecha_gasto = models.DateField()
    categoria = models.CharField(max_length=50, choices=CATEGORIAS, default='IMPREVISTOS')

    def __str__(self):
        return f"{self.descripcion} - ${self.monto}"

class Factura(models.Model):
    TIPOS = (
        ('CUOTA', 'Cuota de Mantenimiento'),
        ('GAS', 'Consumo de Gas'),
        ('EXTRA', 'Cuota Extraordinaria'),
        ('AMONESTACION', 'Amonestación'),
    )
    ESTADOS_PAGO = (
        ('PENDIENTE', 'Pendiente'),
        ('PARCIAL', 'Abono Parcial'),
        ('PAGADO', 'Pagado'),
        ('VENCIDO', 'Vencido'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='facturas')
    
    tipo = models.CharField(max_length=20, choices=TIPOS, default='CUOTA')
    concepto = models.CharField(max_length=255)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    
    fecha_emision = models.DateField(default=timezone.now)
    fecha_vencimiento = models.DateField()
    fecha_pago = models.DateField(null=True, blank=True)
    
    estado = models.CharField(max_length=10, choices=ESTADOS_PAGO, default='PENDIENTE')

    # --- CAMPOS AGREGADOS PARA PAGOS PARCIALES ---
    monto_pagado = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    saldo_pendiente = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    mora_acumulada = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    fecha_ultima_mora = models.DateField(null=True, blank=True, help_text="Fecha de la última aplicación de mora")
    # ---------------------------------------------

    def __str__(self):
        return f"{self.concepto} - {self.usuario.username} (${self.monto})"

class LecturaGas(models.Model):
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    apartamento = models.ForeignKey(Apartamento, on_delete=models.CASCADE)
    
    fecha_lectura = models.DateField(default=timezone.now)
    
    lectura_anterior = models.DecimalField(max_digits=10, decimal_places=3)
    lectura_actual = models.DecimalField(max_digits=10, decimal_places=3)
    precio_galon_mes = models.DecimalField(max_digits=6, decimal_places=2)
    
    # Default decimal para evitar conflictos con float
    factor_conversion = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('1.20'))
    
    consumo_galones = models.DecimalField(max_digits=12, decimal_places=3, blank=True, null=True)
    total_a_pagar = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)
    
    factura_generada = models.ForeignKey(Factura, on_delete=models.SET_NULL, null=True, blank=True)

    def save(self, *args, **kwargs):
        # 1. Consumo m3
        consumo_m3 = self.lectura_actual - self.lectura_anterior
        if consumo_m3 < 0:
            consumo_m3 = Decimal('0.000')
        
        # 2. Convertir factor a Decimal para cálculo seguro
        factor_seguro = Decimal(str(self.factor_conversion))
        
        # 3. Calcular galones con 3 decimales
        self.consumo_galones = (consumo_m3 * factor_seguro).quantize(Decimal('0.001'))
        
        # 4. Calculamos dinero con 2 decimales (monto a pagar)
        self.total_a_pagar = (self.consumo_galones * self.precio_galon_mes).quantize(Decimal('0.01'))
        
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Lectura {self.apartamento} - {self.fecha_lectura}"
    

class Aviso(models.Model):
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    titulo = models.CharField(max_length=100, help_text="Título del anuncio")
    mensaje = models.TextField(help_text="Detalle de la noticia")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.titulo} - {self.fecha_creacion.date()}"

class Incidencia(models.Model):
    ESTADOS = [
        ('PENDIENTE', '🔴 Pendiente'),
        ('EN_PROCESO', '🟠 En Proceso'),
        ('RESUELTO', '🟢 Resuelto'),
        ('RECHAZADO', '⚪ Rechazado'),
    ]
    
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE)
    titulo = models.CharField(max_length=100)
    descripcion = models.TextField()
    foto = models.ImageField(upload_to='incidencias/', blank=True, null=True) 
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PENDIENTE')
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    comentario_admin = models.TextField(blank=True, null=True, help_text="Respuesta de la administración")

    def __str__(self):
        return f"{self.titulo} - {self.usuario.username}"
    
class ReportePago(models.Model):
    # --- TUS ESTADOS ORIGINALES (INTACTOS) ---
    ESTADOS = [
        ('PENDIENTE', 'Pendiente de Revisión'),
        ('APROBADO', 'Aprobado'),
        ('RECHAZADO', 'Rechazado'),
    ]

    # --- AGREGAMOS ESTO (FALTABA DEFINIRLO) ---
    OPCIONES_TIPO = [
        ('MANTENIMIENTO', 'Cuota / Mantenimiento'),
        ('GAS', 'Consumo de Gas'),
        ('AMONESTACION', 'Amonestación / Multa'),
        ('OTRO', 'Otro')
    ]

    # --- TUS CAMPOS ORIGINALES (INTACTOS) ---
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE)
    fecha_reporte = models.DateTimeField(auto_now_add=True)
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    comprobante = models.ImageField(upload_to='comprobantes/', blank=True, null=True)
    nota_usuario = models.TextField(blank=True, null=True, help_text="Ej: Pago de Marzo y Abril")
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PENDIENTE')
    comentario_admin = models.TextField(blank=True, null=True)
    
    # --- CAMPO NUEVO (AHORA SÍ FUNCIONA PORQUE OPCIONES_TIPO YA EXISTE ARRIBA) ---
    tipo_pago = models.CharField(max_length=20, choices=OPCIONES_TIPO, default='MANTENIMIENTO')

    def __str__(self):
        return f"Pago ${self.monto} - {self.usuario.username}"
    
class IngresoExtraordinario(models.Model):
    CATEGORIAS = [
        ('CONTROL', 'Venta de Control/Token'),
        ('BBQ', 'Uso de Gas BBQ'),
        ('MULTA', 'Multa / Sanción'),
        ('DANOS', 'Cobro por Daños (Sillas/Áreas)'),
        ('OTROS', 'Otros Ingresos'),
    ]

    Apartamento = models.ForeignKey('Apartamento', on_delete=models.CASCADE, verbose_name="Apartamento/Unidad")
    categoria = models.CharField(max_length=20, choices=CATEGORIAS, default='OTROS')
    concepto_detalle = models.CharField(max_length=255, help_text="Ej: Control portón negro - Apto 302")
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    fecha_pago = models.DateField(auto_now_add=True)
    comprobante = models.CharField(max_length=50, blank=True, null=True, help_text="No. de recibo físico")

    def __str__(self):
        return f"{self.concepto_detalle} - {self.monto} (Apto {self.Apartamento.numero})"
    

class Bitacora(models.Model):
    NIVELES = [
        ('INFO', 'Información'),
        ('WARNING', 'Advertencia/Modificación'),
        ('DANGER', 'Crítico/Eliminación')
    ]

    residencial = models.ForeignKey('Residencial', on_delete=models.CASCADE)
    usuario = models.ForeignKey('Usuario', on_delete=models.SET_NULL, null=True, blank=True, help_text="Quién hizo la acción")
    modulo = models.CharField(max_length=50) # Ej: 'FINANZAS', 'SISTEMA', 'RESERVAS'
    accion = models.TextField() # Ej: 'Registró un pago de $5,000 al apto 202'
    nivel = models.CharField(max_length=20, choices=NIVELES, default='INFO')
    fecha = models.DateTimeField(auto_now_add=True) # Guarda la fecha y hora exacta automáticamente

    def __str__(self):
        return f"{self.fecha.strftime('%d/%m/%Y %H:%M')} - {self.usuario} - {self.accion}"

# ---------------------------------------------------------
# 6. Módulo de Marketplace (Clasificados Globales)
# ---------------------------------------------------------

class CategoriaMarketplace(models.Model):
    nombre = models.CharField(max_length=50, unique=True, help_text="Ej: Muebles, Vehículos, Servicios")
    icono = models.CharField(max_length=50, blank=True, null=True, help_text="Clase de FontAwesome (ej: fas fa-couch)")

    def __str__(self):
        return self.nombre

class ProductoMarketplace(models.Model):
    ESTADOS = [
        ('ACTIVO', 'Activo'),
        ('VENDIDO', 'Vendido'),
        ('INACTIVO', 'Inactivo (Pausado)'),
        ('VENCIDO', 'Vencido (Expirado)')
    ]
    
    # Aunque es global, guardamos el residencial del vendedor para mostrar "Ubicación"
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE)
    vendedor = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='productos_marketplace')
    categoria = models.ForeignKey(CategoriaMarketplace, on_delete=models.SET_NULL, null=True)
    
    titulo = models.CharField(max_length=150)
    descripcion = models.TextField()
    precio = models.DecimalField(max_digits=12, decimal_places=2)
    imagen = models.ImageField(upload_to='marketplace/', blank=True, null=True)
    
    estado = models.CharField(max_length=20, choices=ESTADOS, default='ACTIVO')
    fecha_publicacion = models.DateTimeField(auto_now_add=True)
    fecha_expiracion = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        # Si el producto es nuevo o se va a republicar, asegurar que la fecha de expiración sea a 30 días
        if not self.fecha_expiracion:
            from django.utils import timezone
            from datetime import timedelta
            self.fecha_expiracion = timezone.now() + timedelta(days=30)
            
        # Si la fecha de expiración ya pasó y sigue ACTIVO, lo pasamos a VENCIDO
        # (Esto es una protección adicional, aunque el limpiador o las vistas también filtren)
        if self.fecha_expiracion and self.pk:
            from django.utils import timezone
            if self.fecha_expiracion < timezone.now() and self.estado == 'ACTIVO':
                self.estado = 'VENCIDO'

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.titulo} - {self.vendedor.username}"

# ---------------------------------------------------------
# 7. Módulo de Recursos Humanos y Nómina
# ---------------------------------------------------------

class Empleado(models.Model):
    CARGOS = [
        ('CONSERJE', 'Conserje'),
        ('SEGURIDAD', 'Seguridad / Vigilante'),
        ('JARDINERO', 'Jardinero'),
        ('MANTENIMIENTO', 'Mantenimiento General'),
        ('ADMINISTRATIVO', 'Administrativo'),
        ('OTRO', 'Otro')
    ]
    TIPOS_CONTRATO = [
        ('FIJO', 'Contrato Fijo'),
        ('TEMPORAL', 'Contrato Temporal'),
    ]

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='empleados')
    nombre_completo = models.CharField(max_length=150)
    cedula = models.CharField(max_length=20, blank=True, null=True, help_text="Cédula o Pasaporte")
    cargo = models.CharField(max_length=50, choices=CARGOS, default='CONSERJE')
    salario_base = models.DecimalField(max_digits=10, decimal_places=2, help_text="Salario mensual base")
    fecha_contratacion = models.DateField(default=timezone.now)
    activo = models.BooleanField(default=True)

    tipo_contrato = models.CharField(max_length=15, choices=TIPOS_CONTRATO, default='FIJO')
    fecha_inicio_contrato = models.DateField(null=True, blank=True)
    fecha_fin_contrato = models.DateField(null=True, blank=True)
    pago_unico = models.BooleanField(default=False, help_text="Pago único por servicio (para temporales)")
    fecha_salida = models.DateField(null=True, blank=True)
    motivo_salida = models.TextField(blank=True, null=True)

    def esta_disponible_para_pago(self, fecha=None):
        if not self.activo:
            return False
        if self.tipo_contrato == 'TEMPORAL' and self.fecha_fin_contrato:
            hoy = fecha or timezone.now().date()
            if self.fecha_fin_contrato < hoy:
                return False
        return True

    @property
    def temporal_vencido(self):
        return (
            self.tipo_contrato == 'TEMPORAL'
            and self.fecha_fin_contrato is not None
            and self.fecha_fin_contrato < timezone.now().date()
        )

    def __str__(self):
        return f"{self.nombre_completo} - {self.get_cargo_display()}"

class PagoNomina(models.Model):
    TIPOS_PAGO = [
        ('MENSUAL', 'Mensual (100% Salario)'),
        ('QUINCENAL', 'Quincena (50% Salario)'),
        ('DOBLE_SUELDO', 'Doble Sueldo / Regalía (100% Salario)'),
        ('SERVICIO_UNICO', 'Pago Único por Servicio (100%)'),
    ]

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='pagos')
    fecha_pago = models.DateTimeField(auto_now_add=True)
    periodo = models.CharField(max_length=50, help_text="Ej: Mayo 2026")
    tipo_pago = models.CharField(max_length=20, choices=TIPOS_PAGO, default='MENSUAL')
    
    salario_base_pagado = models.DecimalField(max_digits=10, decimal_places=2)
    monto_extra = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    concepto_extra = models.CharField(max_length=200, blank=True, null=True, help_text="Ej: Bono por limpieza profunda")
    monto_total = models.DecimalField(max_digits=10, decimal_places=2)
    
    # Vinculación directa con la contabilidad
    gasto_asociado = models.OneToOneField('Gasto', on_delete=models.SET_NULL, null=True, blank=True, related_name='pago_nomina_origen')

    class Meta:
        ordering = ['-fecha_pago', '-id']

    def __str__(self):
        return f"Pago {self.periodo} a {self.empleado.nombre_completo} (${self.monto_total})"

# ---------------------------------------------------------
# MÓDULO SAAS (Facturación Interna de la Plataforma)
# ---------------------------------------------------------

class PlanSuscripcion(models.Model):
    nombre = models.CharField(max_length=50, help_text="Ej: Plan Básico, Plan Premium")
    precio_por_apartamento = models.DecimalField(max_digits=8, decimal_places=2, default=1.00)
    precio_usuario_extra = models.DecimalField(max_digits=8, decimal_places=2, default=5.00)
    precio_modulo_seguridad = models.DecimalField(max_digits=8, decimal_places=2, default=15.00, help_text="Precio extra por el módulo de seguridad")
    dias_prueba_default = models.IntegerField(default=30)
    activo = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.nombre} (${self.precio_por_apartamento}/apto)"

class ServicioAdicional(models.Model):
    nombre = models.CharField(max_length=100, help_text="Ej: Soporte Premium 24/7, Módulo Contable Avanzado")
    precio_mensual = models.DecimalField(max_digits=8, decimal_places=2, default=0.00)
    activo = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.nombre} (${self.precio_mensual}/mes)"

class SuscripcionResidencial(models.Model):
    ESTADOS = (
        ('PRUEBA', 'Período de Prueba (Trial)'),
        ('ACTIVA', 'Suscripción Activa'),
        ('SUSPENDIDA', 'Cuenta Suspendida (Morosidad)'),
        ('CANCELADA', 'Cuenta Cancelada'),
    )

    residencial = models.OneToOneField('Residencial', on_delete=models.CASCADE, related_name='suscripcion')
    plan = models.ForeignKey(PlanSuscripcion, on_delete=models.RESTRICT)
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PRUEBA')
    
    fecha_inicio = models.DateField(auto_now_add=True)
    fecha_vencimiento_licencia = models.DateField()
    
    servicios_adicionales = models.ManyToManyField(ServicioAdicional, blank=True)

    def calcular_mensualidad(self):
        from django.db.models import Sum
        from django.db.models.functions import Coalesce
        from decimal import Decimal

        # 1. Cobro Base por Apartamentos
        total_apartamentos = self.residencial.apartamentos.count()
        cobro_base = Decimal(total_apartamentos) * self.plan.precio_por_apartamento

        # 2. Cobro por Usuarios Extras (Admin y Asistentes)
        usuarios_admin = self.residencial.usuario_set.filter(
            rol__in=['ADMIN_RESIDENCIAL', 'ASISTENTE'] 
        ).count()
        
        # 1 Admin principal + 1 Asistente son GRATIS = 2 usuarios libres
        usuarios_facturables = max(0, usuarios_admin - 2)
        cobro_usuarios = Decimal(usuarios_facturables) * self.plan.precio_usuario_extra

        # 3. Servicios Adicionales (Add-ons)
        cobro_servicios = self.servicios_adicionales.aggregate(
            total=Coalesce(Sum('precio_mensual'), Decimal('0.00'))
        )['total']
        
        # 4. Cobro de Módulos Opcionales
        cobro_modulos = Decimal('0.00')
        if self.residencial.modulo_seguridad_activo:
            cobro_modulos += self.plan.precio_modulo_seguridad

        # Total a facturar este mes
        return cobro_base + cobro_usuarios + cobro_servicios + cobro_modulos

    def __str__(self):
        return f"Suscripción de {self.residencial.nombre} - {self.get_estado_display()}"

class FacturaSaaS(models.Model):
    ESTADOS = (
        ('PENDIENTE', 'Pendiente de Pago'),
        ('PAGADA', 'Pagada'),
        ('VENCIDA', 'Vencida'),
        ('CANCELADA', 'Cancelada')
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='facturas_saas')
    suscripcion = models.ForeignKey(SuscripcionResidencial, on_delete=models.SET_NULL, null=True)
    concepto = models.CharField(max_length=200, help_text="Ej: Mensualidad SaaS - Mayo 2026")
    periodo = models.DateField(null=True, blank=True, help_text="Primer día del mes facturado")
    monto = models.DecimalField(max_digits=10, decimal_places=2)
    fecha_emision = models.DateField(auto_now_add=True)
    fecha_vencimiento = models.DateField()
    estado = models.CharField(max_length=20, choices=ESTADOS, default='PENDIENTE')
    fecha_pago = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['residencial', 'periodo'],
                condition=models.Q(periodo__isnull=False) & ~models.Q(estado='CANCELADA'),
                name='unique_factura_saas_activa_por_periodo'
            )
        ]

    def __str__(self):
        return f"{self.residencial.nombre} - {self.concepto} - ${self.monto}"

# ---------------------------------------------------------
# MÓDULO DE SEGURIDAD Y VISITAS
# ---------------------------------------------------------

class Visita(models.Model):
    ESTADOS = (
        ('ESPERADA', 'Esperada'),
        ('EN_CURSO', 'En Curso (Dentro)'),
        ('FINALIZADA', 'Finalizada (Salió)'),
        ('CANCELADA', 'Cancelada')
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='visitas')
    apartamento = models.ForeignKey(Apartamento, on_delete=models.CASCADE, related_name='visitas_esperadas')
    residente = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='mis_visitas_registradas')
    
    nombre_visitante = models.CharField(max_length=150)
    cedula_visitante = models.CharField(max_length=50, blank=True, null=True)
    placa_vehiculo = models.CharField(max_length=20, blank=True, null=True)
    
    fecha_esperada = models.DateField()
    
    hora_entrada = models.DateTimeField(null=True, blank=True)
    hora_salida = models.DateTimeField(null=True, blank=True)
    
    estado = models.CharField(max_length=20, choices=ESTADOS, default='ESPERADA')
    
    reserva_asociada = models.ForeignKey(Reserva, on_delete=models.CASCADE, null=True, blank=True, related_name='invitados')
    
    fecha_registro = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.nombre_visitante} -> {self.apartamento.numero} ({self.get_estado_display()})"


class Categoria(models.Model):
    TIPO_CHOICES = (
        ('GASTO', 'Gasto'),
        ('INGRESO', 'Ingreso'),
    )
    
    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='categorias')
    nombre = models.CharField(max_length=100)
    codigo = models.CharField(max_length=50)  # Ej: 'COMPRAS_GAS', 'MANT_ASCENSOR'
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES)
    activo = models.BooleanField(default=True)
    
    class Meta:
        unique_together = ('residencial', 'nombre', 'tipo')
        
    def __str__(self):
        return f"{self.nombre} ({self.tipo}) - {self.residencial.nombre}"


# Receptor de señal para inicializar categorías cuando se crea un Residencial
from django.db.models.signals import post_save
from django.dispatch import receiver

# Listas de categorías por defecto
CATEGORIAS_GASTO_DEFAULT = [
    ('COMPRAS_GAS', 'Compras Gas (Camión)'),
    ('COMPRAS_GENERALES', 'Compras Generales (Insumos, limpieza, etc.)'),
    ('SERV_ELECTRICIDAD', 'Servicios: Electricidad'),
    ('SERV_AGUA', 'Servicios: Agua'),
    ('SERV_INTERNET', 'Servicios: Teléfono e Internet'),
    ('SERV_AYUNTAMIENTO', 'Servicios: Ayuntamiento (Recogida de basura/tasas)'),
    ('MANT_GENERAL', 'Mantenimiento y Reparaciones Generales'),
    ('MANT_PISCINA', 'Mantenimiento de Piscina'),
    ('MANT_ASCENSORES', 'Mantenimiento de Ascensores'),
    ('JARDINERIA', 'Jardinería y Áreas Verdes'),
    ('FUMIGACION', 'Fumigación y Control de Plagas'),
    ('NOMINA', 'Nómina y Personal (Conserjes, seguridad, etc.)'),
    ('HONORARIOS_PROF', 'Honorarios Profesionales (Contables, legales)'),
    ('SEGUROS', 'Seguros (Pólizas del edificio)'),
    ('IMPUESTOS', 'Impuestos'),
    ('DONACIONES', 'Donaciones'),
    ('IMPREVISTOS', 'Imprevistos y Caja Chica'),
]

CATEGORIAS_INGRESO_DEFAULT = [
    ('CONTROL', 'Venta de Control/Token'),
    ('BBQ', 'Uso de Gas BBQ'),
    ('MULTA', 'Multa / Sanción'),
    ('DANOS', 'Cobro por Daños (Sillas/Áreas)'),
    ('OTROS', 'Otros Ingresos'),
]

@receiver(post_save, sender=Residencial)
def inicializar_categorias_residencial(sender, instance, created, **kwargs):
    if created:
        for codigo, nombre in CATEGORIAS_GASTO_DEFAULT:
            Categoria.objects.get_or_create(
                residencial=instance,
                codigo=codigo,
                tipo='GASTO',
                defaults={'nombre': nombre, 'activo': True}
            )
        for codigo, nombre in CATEGORIAS_INGRESO_DEFAULT:
            Categoria.objects.get_or_create(
                residencial=instance,
                codigo=codigo,
                tipo='INGRESO',
                defaults={'nombre': nombre, 'activo': True}
            )


class AumentoCuotaProgramado(models.Model):
    ALCANCES = (
        ('TODOS', 'Todo el residencial'),
        ('SELECCION', 'Apartamentos seleccionados'),
    )
    TIPOS_AUMENTO = (
        ('MONTO_NUEVO', 'Monto nuevo fijo ($)'),
        ('AUMENTO_FIJO', 'Aumento fijo (+$)'),
        ('PORCENTAJE', 'Porcentaje (+%)'),
    )
    ESTADOS = (
        ('PROGRAMADO', 'Programado'),
        ('APLICADO', 'Aplicado'),
        ('CANCELADO', 'Cancelado'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='aumentos_cuota')
    alcance = models.CharField(max_length=15, choices=ALCANCES, default='TODOS')
    tipo_aumento = models.CharField(max_length=15, choices=TIPOS_AUMENTO, default='PORCENTAJE')
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    mes_vigencia = models.DateField(help_text="Primer día del mes a partir del cual aplica el aumento")
    motivo = models.CharField(max_length=200, blank=True, null=True)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='PROGRAMADO')

    programado_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='aumentos_programados'
    )
    fecha_programacion = models.DateTimeField(auto_now_add=True)
    fecha_aplicacion = models.DateTimeField(null=True, blank=True)

    def calcular_nueva_cuota(self, cuota_actual):
        from decimal import ROUND_HALF_UP
        cuota = Decimal(cuota_actual or 0)
        val = Decimal(self.valor or 0)
        if self.tipo_aumento == 'MONTO_NUEVO':
            nueva = val
        elif self.tipo_aumento == 'AUMENTO_FIJO':
            nueva = cuota + val
        elif self.tipo_aumento == 'PORCENTAJE':
            nueva = cuota * (Decimal('1') + (val / Decimal('100')))
        else:
            nueva = cuota
        if nueva < 0:
            nueva = Decimal('0.00')
        return nueva.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    def __str__(self):
        return f"Aumento {self.mes_vigencia.strftime('%Y-%m')} ({self.get_estado_display()}) - {self.residencial.nombre}"


class DetalleAumentoCuota(models.Model):
    ESTADOS = (
        ('PROGRAMADO', 'Programado'),
        ('APLICADO', 'Aplicado'),
        ('CANCELADO', 'Cancelado'),
    )

    aumento = models.ForeignKey(AumentoCuotaProgramado, on_delete=models.CASCADE, related_name='detalles')
    apartamento = models.ForeignKey(Apartamento, on_delete=models.CASCADE, related_name='historial_cuotas')
    cuota_anterior = models.DecimalField(max_digits=10, decimal_places=2)
    cuota_nueva = models.DecimalField(max_digits=10, decimal_places=2)
    estado = models.CharField(max_length=15, choices=ESTADOS, default='PROGRAMADO')
    fecha_aplicacion = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('aumento', 'apartamento')

    def __str__(self):
        return f"{self.apartamento.numero}: {self.cuota_anterior} -> {self.cuota_nueva} ({self.estado})"


class Amonestacion(models.Model):
    TIPOS = (
        ('MONETARIA', 'Monetaria'),
        ('SUSPENSION', 'Suspensión de Área Social'),
        ('AMBAS', 'Monetaria y Suspensión'),
    )
    ESTADOS = (
        ('ACTIVA', 'Activa'),
        ('ANULADA', 'Anulada'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='amonestaciones')
    apartamento = models.ForeignKey(Apartamento, on_delete=models.CASCADE, related_name='amonestaciones')
    tipo = models.CharField(max_length=15, choices=TIPOS)
    motivo = models.TextField()
    fecha = models.DateField(default=timezone.now)

    monto = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    fecha_inicio_suspension = models.DateField(null=True, blank=True)
    fecha_fin_suspension = models.DateField(null=True, blank=True)

    factura_generada = models.ForeignKey(
        Factura, on_delete=models.SET_NULL, null=True, blank=True, related_name='amonestacion_origen'
    )
    estado = models.CharField(max_length=15, choices=ESTADOS, default='ACTIVA')

    creado_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='amonestaciones_creadas'
    )
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    anulado_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='amonestaciones_anuladas'
    )
    fecha_anulacion = models.DateTimeField(null=True, blank=True)
    motivo_anulacion = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"Amonestación {self.apartamento.numero} ({self.get_tipo_display()}) - {self.get_estado_display()}"


class GestionMora(models.Model):
    TIPOS = (
        ('CONDONACION', 'Condonación'),
        ('AJUSTE', 'Ajuste por acuerdo'),
    )
    ESTADOS = (
        ('ACTIVO', 'Activo'),
        ('REVERTIDO', 'Revertido'),
    )

    residencial = models.ForeignKey(Residencial, on_delete=models.CASCADE, related_name='gestiones_mora')
    apartamento = models.ForeignKey(Apartamento, on_delete=models.CASCADE, related_name='gestiones_mora')
    factura = models.ForeignKey(Factura, on_delete=models.SET_NULL, null=True, blank=True, related_name='gestiones_mora')
    mes = models.DateField(help_text="Primer día del mes al que corresponde la mora")
    tipo = models.CharField(max_length=15, choices=TIPOS)

    monto_mora_original = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    monto_mora_nuevo = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    excedente_saldo_favor = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    motivo = models.TextField()
    estado = models.CharField(max_length=15, choices=ESTADOS, default='ACTIVO')

    realizado_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='gestiones_mora_realizadas'
    )
    rol_ejecutor = models.CharField(max_length=25)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    revertido_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='gestiones_mora_revertidas'
    )
    rol_reversion = models.CharField(max_length=25, blank=True, null=True)
    fecha_reversion = models.DateTimeField(null=True, blank=True)
    motivo_reversion = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"{self.get_tipo_display()} Apto {self.apartamento.numero} ({self.mes.strftime('%Y-%m')}) - {self.get_estado_display()}"
