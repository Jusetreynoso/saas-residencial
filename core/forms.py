from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from django.utils import timezone
from datetime import timedelta, datetime
# IMPORTANTE: Agregamos Usuario a esta lista y quitamos la importación de 'auth.User'
from .models import Reserva, AreaSocial, BloqueoFecha, LecturaGas, Apartamento, Gasto, Aviso, Usuario, Incidencia, ReportePago, IngresoExtraordinario, Residencial, PlanSuscripcion, ProductoMarketplace, CategoriaMarketplace, Empleado, PagoNomina, Visita, Categoria, AumentoCuotaProgramado, Amonestacion

# ==========================================
# 1. FORMULARIO DE RESERVAS
# ==========================================
class ReservaForm(forms.ModelForm):
    class Meta:
        model = Reserva
        fields = ['area_social', 'fecha_solicitud', 'hora_inicio', 'hora_fin']
        
        widgets = {
            'fecha_solicitud': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Selecciona fecha...'}),
            'area_social': forms.Select(attrs={'class': 'form-select'}),
            'hora_inicio': forms.TimeInput(attrs={'type': 'time', 'class': 'form-control'}),
            'hora_fin': forms.TimeInput(attrs={'type': 'time', 'class': 'form-control'}),
        }
        labels = {
            'area_social': '¿Qué área deseas reservar?',
            'fecha_solicitud': '¿Para cuándo?',
            'hora_inicio': 'Hora Inicio',
            'hora_fin': 'Hora Fin'
        }

    def __init__(self, user, *args, **kwargs):
        self.user = user 
        super().__init__(*args, **kwargs)
        if user.residencial:
            self.fields['area_social'].queryset = AreaSocial.objects.filter(residencial=user.residencial)

    def clean(self):
        cleaned_data = super().clean()
        fecha = cleaned_data.get('fecha_solicitud')
        inicio = cleaned_data.get('hora_inicio')
        fin = cleaned_data.get('hora_fin')
        residencial = self.user.residencial

        if not (fecha and inicio and fin and residencial):
            return 

        # 1. VALIDAR SI EL DÍA ESTÁ BLOQUEADO POR EL ADMIN
        bloqueo = BloqueoFecha.objects.filter(residencial=residencial, fecha=fecha).first()
        if bloqueo:
            raise ValidationError(f"⛔ No se pueden hacer reservas este día. Motivo: {bloqueo.motivo}")

        # 2. VALIDAR ANTICIPACIÓN
        hoy = timezone.now().date()
        dias_diferencia = (fecha - hoy).days

        if dias_diferencia < residencial.dias_minimos_anticipacion:
            raise ValidationError(f"Debes reservar con al menos {residencial.dias_minimos_anticipacion} días de anticipación.")
        
        if dias_diferencia > residencial.dias_maximos_anticipacion:
            raise ValidationError(f"No puedes reservar con más de {residencial.dias_maximos_anticipacion} días de adelanto.")

        # 3. VALIDAR HORARIO
        dummy_date = datetime.now().date()
        dt_inicio = datetime.combine(dummy_date, inicio)
        dt_fin = datetime.combine(dummy_date, fin)

        if dt_fin <= dt_inicio:
            raise ValidationError("La hora de fin debe ser después de la hora de inicio.")

        duracion = (dt_fin - dt_inicio).total_seconds() / 3600 
        
        if duracion > residencial.duracion_maxima_horas:
            raise ValidationError(f"La duración máxima permitida es de {residencial.duracion_maxima_horas} horas. Estás solicitando {duracion:.1f} horas.")

        return cleaned_data

# ==========================================
# 2. FORMULARIO DE FACTURACIÓN DE GAS (MODIFICADO)
# ==========================================
class LecturaGasForm(forms.ModelForm):
    class Meta:
        model = LecturaGas
        # Incluimos TODOS los campos para que no desaparezcan del HTML
        fields = ['apartamento', 'lectura_anterior', 'lectura_actual', 'precio_galon_mes', 'fecha_lectura']
        
        widgets = {
            'apartamento': forms.Select(attrs={'class': 'form-select'}),
            'fecha_lectura': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            
            # CAMBIO: Se elimina 'readonly' para permitir edición manual si es necesario
            'lectura_anterior': forms.NumberInput(attrs={
                'class': 'form-control', 
                'step': '0.001',
                'placeholder': '0.000'
            }),
            
            # Permite 3 decimales (123.456)
            'lectura_actual': forms.NumberInput(attrs={
                'class': 'form-control', 
                'step': '0.001',   
                'placeholder': '0.000'
            }),
            
            'precio_galon_mes': forms.NumberInput(attrs={
                'class': 'form-control', 
                'step': '0.01', 
                'placeholder': '0.00'
            }),
        }
        labels = {
            'lectura_anterior': 'Lectura Anterior (m3)',
            'lectura_actual': 'Lectura Actual (m3)',
            'precio_galon_mes': 'Precio Compra Galón ($)',
            'fecha_lectura': 'Fecha de Corte'
        }

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if user.residencial:
            self.fields['apartamento'].queryset = Apartamento.objects.filter(
                residencial=user.residencial
            ).order_by('numero')
            
            # Pre-llenar precio (Opcional)
            ultimo = LecturaGas.objects.filter(residencial=user.residencial).last()
            if ultimo:
                self.fields['precio_galon_mes'].initial = ultimo.precio_galon_mes

    # Validación para asegurar que la lectura no sea regresiva
    def clean(self):
        cleaned_data = super().clean()
        lectura_anterior = cleaned_data.get("lectura_anterior")
        lectura_actual = cleaned_data.get("lectura_actual")

        if lectura_actual is not None and lectura_anterior is not None:
            if lectura_actual < lectura_anterior:
                self.add_error('lectura_actual', "La lectura actual no puede ser menor a la lectura anterior.")
        
        return cleaned_data

# ==========================================
# 3. FORMULARIO DE GASTOS
# ==========================================
class GastoForm(forms.ModelForm):
    class Meta:
        model = Gasto
        fields = ['descripcion', 'monto', 'fecha_gasto', 'categoria']
        
        widgets = {
            'descripcion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Pago Luz Área Común'}),
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00'}),
            'fecha_gasto': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'categoria': forms.Select(attrs={'class': 'form-select'}),
        }
        labels = {
            'descripcion': 'Descripción del Gasto',
            'fecha_gasto': 'Fecha de Factura',
        }

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if user and user.residencial:
            categorias = Categoria.objects.filter(
                residencial=user.residencial, 
                tipo='GASTO', 
                activo=True
            ).order_by('nombre')
            self.fields['categoria'].choices = [(c.codigo, c.nombre) for c in categorias]

# ==========================================
# 4. FORMULARIO DE AVISOS
# ==========================================
class AvisoForm(forms.ModelForm):
    class Meta:
        model = Aviso
        fields = ['titulo', 'mensaje']
        
        widgets = {
            'titulo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Mantenimiento de Elevador'}),
            'mensaje': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Escribe aquí los detalles...'}),
        }

# ==========================================
# 5. GESTIÓN DE USUARIOS
# ==========================================
class RegistroVecinoForm(forms.ModelForm):
    # Campo extra para seleccionar apartamento
    apartamento = forms.ModelChoiceField(
        queryset=None, 
        required=False, 
        label="Asignar Apartamento",
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    class Meta:
        model = Usuario 
        fields = ['username', 'first_name', 'last_name', 'email', 'password', 'telefono', 'rol'] 
        
        widgets = {
            'password': forms.PasswordInput(attrs={'class': 'form-control'}),
            'username': forms.TextInput(attrs={'class': 'form-control'}),
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 809-555-5555'}),
            'rol': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, admin_user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if admin_user.residencial:
            self.fields['apartamento'].queryset = Apartamento.objects.filter(residencial=admin_user.residencial)
            
        # Ocultar roles de súper administrador al administrador residencial
        ROLES_PERMITIDOS = [
            ('RESIDENTE', 'Residente'),
            ('ASISTENTE', 'Asistente Administrativo'),
            ('SEGURIDAD', 'Personal de Seguridad / Recepción'),
        ]
        self.fields['rol'].choices = ROLES_PERMITIDOS

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"]) 
        if commit:
            user.save()
        return user


class IncidenciaForm(forms.ModelForm):
    class Meta:
        model = Incidencia
        fields = ['titulo', 'descripcion', 'foto']
        widgets = {
            'titulo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Bombillo quemado en pasillo'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Detalles del problema...'}),
            'foto': forms.FileInput(attrs={'class': 'form-control'}),
        }

class EditarVecinoForm(forms.ModelForm):
    class Meta:
        model = Usuario
        fields = ['first_name', 'last_name', 'email', 'telefono', 'apartamento', 'rol']
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'telefono': forms.TextInput(attrs={'class': 'form-control'}),
            'apartamento': forms.Select(attrs={'class': 'form-select'}),
            'rol': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, admin_user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if admin_user and admin_user.residencial:
            self.fields['apartamento'].queryset = Apartamento.objects.filter(residencial=admin_user.residencial)

        ROLES_PERMITIDOS = [
            ('RESIDENTE', 'Residente'),
            ('ASISTENTE', 'Asistente Administrativo'),
            ('SEGURIDAD', 'Personal de Seguridad / Recepción'),
        ]
        self.fields['rol'].choices = ROLES_PERMITIDOS


class AbonoForm(forms.Form):
    usuario = forms.ModelChoiceField(
        queryset=Usuario.objects.none(), 
        label="Vecino",
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    monto = forms.DecimalField(
        max_digits=10, 
        decimal_places=2, 
        label="Monto a Abonar",
        widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00'})
    )
    concepto = forms.CharField(
        max_length=100, 
        label="Concepto / Nota",
        initial="Pago Adelantado",
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Adelanto Marzo 2026'})
    )

    def __init__(self, admin_user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if admin_user:
            self.fields['usuario'].queryset = Usuario.objects.filter(
                residencial=admin_user.residencial,
                rol='RESIDENTE'
            ).order_by('apartamento__numero')

class ReportePagoForm(forms.ModelForm):
    class Meta:
        model = ReportePago
        fields = ['monto', 'tipo_pago', 'comprobante', 'nota_usuario']
        widgets = {
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00'}),
            'tipo_pago': forms.Select(attrs={'class': 'form-select'}),
            'nota_usuario': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Ej: Transferencia Banco Popular...'}),
            'comprobante': forms.FileInput(attrs={'class': 'form-control'}),
        }
        labels = {
            'tipo_pago': 'Concepto del Pago',
            'monto': 'Monto Pagado',
            'comprobante': 'Foto del Comprobante'
        }

class IngresoExtraForm(forms.ModelForm):
    class Meta:
        model = IngresoExtraordinario
        fields = ['Apartamento', 'categoria', 'concepto_detalle', 'monto', 'comprobante']
        widgets = {
            'Apartamento': forms.Select(attrs={'class': 'form-control select2'}),
            'categoria': forms.Select(attrs={'class': 'form-control'}),
            'concepto_detalle': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Describa el motivo...'}),
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'comprobante': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, admin_user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if admin_user and admin_user.residencial:
            self.fields['Apartamento'].queryset = Apartamento.objects.filter(residencial=admin_user.residencial)
            categorias = Categoria.objects.filter(
                residencial=admin_user.residencial, 
                tipo='INGRESO', 
                activo=True
            ).order_by('nombre')
            self.fields['categoria'].choices = [(c.codigo, c.nombre) for c in categorias]

# ==========================================
# 6. SAAS ONBOARDING (SUPERADMIN)
# ==========================================
class ResidencialOnboardingForm(forms.ModelForm):
    plan_suscripcion = forms.ModelChoiceField(
        queryset=PlanSuscripcion.objects.filter(activo=True),
        required=True,
        label="Plan de Suscripción Inicial",
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    class Meta:
        model = Residencial
        fields = ['nombre', 'direccion', 'dia_corte', 'dias_gracia', 'porcentaje_mora']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Torre Libertad'}),
            'direccion': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Dirección completa'}),
            'dia_corte': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 1'}),
            'dias_gracia': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 5'}),
            'porcentaje_mora': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 10'}),
        }

# ==========================================
# 7. MARKETPLACE (Clasificados)
# ==========================================
class ProductoMarketplaceForm(forms.ModelForm):
    class Meta:
        model = ProductoMarketplace
        fields = ['categoria', 'titulo', 'descripcion', 'precio', 'imagen']
        widgets = {
            'categoria': forms.Select(attrs={'class': 'form-select'}),
            'titulo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Juego de Muebles de Sala'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Detalla el estado, uso, etc.'}),
            'precio': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00'}),
            'imagen': forms.FileInput(attrs={'class': 'form-control'}),
        }
        labels = {
            'titulo': 'Título del Anuncio',
            'descripcion': 'Descripción del Producto o Servicio',
            'imagen': 'Foto del Producto'
        }

# ---------------------------------------------------------
# MÓDULO DE RECURSOS HUMANOS Y NÓMINA
# ---------------------------------------------------------

class EmpleadoForm(forms.ModelForm):
    class Meta:
        model = Empleado
        fields = [
            'nombre_completo', 'cedula', 'cargo', 'salario_base', 'fecha_contratacion',
            'tipo_contrato', 'fecha_inicio_contrato', 'fecha_fin_contrato', 'pago_unico', 'activo'
        ]
        widgets = {
            'nombre_completo': forms.TextInput(attrs={'class': 'form-control'}),
            'cedula': forms.TextInput(attrs={'class': 'form-control'}),
            'cargo': forms.Select(attrs={'class': 'form-select'}),
            'salario_base': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0.01'}),
            'fecha_contratacion': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'tipo_contrato': forms.Select(attrs={'class': 'form-select', 'id': 'id_tipo_contrato'}),
            'fecha_inicio_contrato': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_fin_contrato': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'pago_unico': forms.CheckboxInput(attrs={'class': 'form-check-input', 'id': 'id_pago_unico'}),
            'activo': forms.CheckboxInput(attrs={'class': 'form-check-input'})
        }

    def clean_salario_base(self):
        salario = self.cleaned_data.get('salario_base')
        if salario is None or salario <= 0:
            raise ValidationError("El salario base debe ser mayor a 0.")
        return salario

    def clean(self):
        cleaned_data = super().clean()
        tipo = cleaned_data.get('tipo_contrato')
        inicio = cleaned_data.get('fecha_inicio_contrato')
        fin = cleaned_data.get('fecha_fin_contrato')
        pago_unico = cleaned_data.get('pago_unico')

        if tipo == 'TEMPORAL':
            if not inicio:
                self.add_error('fecha_inicio_contrato', "Indica la fecha de inicio para el contrato temporal.")
            if not pago_unico and not fin:
                self.add_error('fecha_fin_contrato', "Indica fecha de fin o marca 'Pago único por servicio'.")
            if inicio and fin and fin < inicio:
                self.add_error('fecha_fin_contrato', "La fecha de fin no puede ser anterior a la fecha de inicio.")
        else:
            cleaned_data['fecha_inicio_contrato'] = None
            cleaned_data['fecha_fin_contrato'] = None
            cleaned_data['pago_unico'] = False

        return cleaned_data

class PagoNominaForm(forms.ModelForm):
    monto_extra = forms.DecimalField(
        max_digits=10, decimal_places=2, required=False, initial=0,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'})
    )

    class Meta:
        model = PagoNomina
        fields = ['tipo_pago', 'periodo', 'monto_extra', 'concepto_extra']
        widgets = {
            'tipo_pago': forms.Select(attrs={'class': 'form-select', 'id': 'id_tipo_pago'}),
            'periodo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Mayo 2026'}),
            'concepto_extra': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Bono por limpieza'}),
        }

    def clean_monto_extra(self):
        from decimal import Decimal
        val = self.cleaned_data.get('monto_extra')
        if val is None:
            return Decimal('0.00')
        if val < 0:
            raise ValidationError("El monto extra no puede ser negativo.")
        return val

# ---------------------------------------------------------
# MÓDULO DE SEGURIDAD Y VISITAS
# ---------------------------------------------------------

class VisitaForm(forms.ModelForm):
    class Meta:
        model = Visita
        fields = ['nombre_visitante', 'cedula_visitante', 'placa_vehiculo', 'fecha_esperada']
        widgets = {
            'nombre_visitante': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Juan Pérez'}),
            'cedula_visitante': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Opcional'}),
            'placa_vehiculo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Opcional'}),
            'fecha_esperada': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }
        labels = {
            'nombre_visitante': 'Nombre Completo del Visitante',
            'cedula_visitante': 'Cédula / Pasaporte',
            'placa_vehiculo': 'Placa del Vehículo (Si aplica)',
            'fecha_esperada': 'Fecha Esperada',
        }


# ---------------------------------------------------------
# AUMENTO PROGRAMADO DE CUOTAS DE MANTENIMIENTO
# ---------------------------------------------------------
class AumentoCuotaForm(forms.ModelForm):
    apartamentos = forms.ModelMultipleChoiceField(
        queryset=Apartamento.objects.none(),
        required=False,
        label="Apartamentos seleccionados",
        widget=forms.CheckboxSelectMultiple()
    )
    mes_vigencia = forms.DateField(
        input_formats=['%Y-%m', '%Y-%m-%d'],
        label="Mes de vigencia",
        widget=forms.DateInput(format='%Y-%m', attrs={'type': 'month', 'class': 'form-control'})
    )

    class Meta:
        model = AumentoCuotaProgramado
        fields = ['alcance', 'tipo_aumento', 'valor', 'mes_vigencia', 'motivo']
        widgets = {
            'alcance': forms.Select(attrs={'class': 'form-select', 'id': 'id_alcance'}),
            'tipo_aumento': forms.Select(attrs={'class': 'form-select', 'id': 'id_tipo_aumento'}),
            'valor': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0.01', 'placeholder': '0.00'}),
            'motivo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Ajuste anual por inflación / mantenimiento'}),
        }
        labels = {
            'alcance': 'Aplicar a',
            'tipo_aumento': 'Tipo de ajuste',
            'valor': 'Valor ($ o %)',
            'motivo': 'Motivo / Nota (Opcional)',
        }

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if user and user.residencial:
            self.fields['apartamentos'].queryset = Apartamento.objects.filter(
                residencial=user.residencial
            ).order_by('numero')

    def clean_valor(self):
        valor = self.cleaned_data.get('valor')
        if valor is None or valor <= 0:
            raise ValidationError("El valor debe ser mayor a 0.")
        return valor

    def clean_mes_vigencia(self):
        mes = self.cleaned_data.get('mes_vigencia')
        if mes:
            mes = mes.replace(day=1)
            primer_dia_actual = timezone.now().date().replace(day=1)
            if mes <= primer_dia_actual:
                raise ValidationError("El mes de vigencia debe ser un mes futuro (posterior al mes actual).")
        return mes

    def clean(self):
        cleaned_data = super().clean()
        alcance = cleaned_data.get('alcance')
        apartamentos = cleaned_data.get('apartamentos')
        if alcance == 'SELECCION' and (not apartamentos or len(apartamentos) == 0):
            self.add_error('apartamentos', "Debes seleccionar al menos un apartamento cuando el alcance es por selección.")
        return cleaned_data


# ---------------------------------------------------------
# MÓDULO DE AMONESTACIONES A APARTAMENTOS
# ---------------------------------------------------------
class AmonestacionForm(forms.ModelForm):
    class Meta:
        model = Amonestacion
        fields = [
            'apartamento', 'tipo', 'fecha', 'motivo',
            'monto', 'fecha_inicio_suspension', 'fecha_fin_suspension'
        ]
        widgets = {
            'apartamento': forms.Select(attrs={'class': 'form-select'}),
            'tipo': forms.Select(attrs={'class': 'form-select', 'id': 'id_tipo_amonestacion'}),
            'fecha': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'motivo': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Describe el motivo de la amonestación...'}),
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0.01', 'placeholder': '0.00'}),
            'fecha_inicio_suspension': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
            'fecha_fin_suspension': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        }
        labels = {
            'apartamento': 'Apartamento',
            'tipo': 'Tipo de amonestación',
            'fecha': 'Fecha de la amonestación',
            'motivo': 'Motivo',
            'monto': 'Monto de la multa ($)',
            'fecha_inicio_suspension': 'Inicio de suspensión',
            'fecha_fin_suspension': 'Fin de suspensión',
        }

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if user and user.residencial:
            self.fields['apartamento'].queryset = Apartamento.objects.filter(
                residencial=user.residencial
            ).order_by('numero')
        self.fields['fecha'].initial = timezone.now().date()

    def clean(self):
        cleaned_data = super().clean()
        tipo = cleaned_data.get('tipo')
        apartamento = cleaned_data.get('apartamento')
        monto = cleaned_data.get('monto')
        inicio = cleaned_data.get('fecha_inicio_suspension')
        fin = cleaned_data.get('fecha_fin_suspension')

        if tipo in ['MONETARIA', 'AMBAS']:
            if monto is None or monto <= 0:
                self.add_error('monto', "Debes indicar un monto mayor a 0 para amonestaciones monetarias.")
            if apartamento and not apartamento.habitantes.exists():
                self.add_error('apartamento', "Este apartamento no tiene usuarios asignados para generar el cargo.")
        else:
            cleaned_data['monto'] = None

        if tipo in ['SUSPENSION', 'AMBAS']:
            if not inicio:
                self.add_error('fecha_inicio_suspension', "Debes indicar la fecha de inicio de la suspensión.")
            if not fin:
                self.add_error('fecha_fin_suspension', "Debes indicar la fecha de fin de la suspensión.")
            if inicio and fin and fin < inicio:
                self.add_error('fecha_fin_suspension', "La fecha de fin no puede ser anterior a la fecha de inicio.")
        else:
            cleaned_data['fecha_inicio_suspension'] = None
            cleaned_data['fecha_fin_suspension'] = None

        return cleaned_data