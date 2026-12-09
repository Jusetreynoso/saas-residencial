from django.test import TestCase
from django.contrib.auth import get_user_model
from core.models import Residencial, Categoria, Apartamento
from core.forms import GastoForm, IngresoExtraForm

Usuario = get_user_model()

class CategoriaTestCase(TestCase):
    def setUp(self):
        # 1. Crear residenciales de prueba (esto disparará el signal de inicialización)
        self.res1 = Residencial.objects.create(
            nombre="Torre A",
            direccion="Calle 1",
            dia_corte=1,
            dias_gracia=15,
            porcentaje_mora=5.00
        )
        self.res2 = Residencial.objects.create(
            nombre="Torre B",
            direccion="Calle 2",
            dia_corte=5,
            dias_gracia=10,
            porcentaje_mora=10.00
        )
        
        # Crear usuarios administradores para cada residencial
        self.admin1 = Usuario.objects.create_user(
            username="admin1",
            password="password123",
            rol="ADMIN_RESIDENCIAL",
            residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin2",
            password="password123",
            rol="ADMIN_RESIDENCIAL",
            residencial=self.res2
        )
        
        # Crear apartamentos para pruebas de IngresoExtraForm
        self.apto1 = Apartamento.objects.create(residencial=self.res1, numero="101", monto_cuota=1500)
        self.apto2 = Apartamento.objects.create(residencial=self.res2, numero="201", monto_cuota=2000)

    def test_inicializacion_categorias_por_defecto(self):
        """Verifica que el signal post_save cree las categorías por defecto en cada residencial."""
        cats_res1 = Categoria.objects.filter(residencial=self.res1)
        cats_res2 = Categoria.objects.filter(residencial=self.res2)
        
        # Deben haberse creado 17 categorías de gasto y 5 de ingreso = 22 categorías totales por residencial
        self.assertEqual(cats_res1.count(), 22)
        self.assertEqual(cats_res2.count(), 22)
        
        # Verificar algunas categorías de gasto específicas
        self.assertTrue(cats_res1.filter(codigo="NOMINA", tipo="GASTO").exists())
        self.assertTrue(cats_res1.filter(codigo="COMPRAS_GAS", tipo="GASTO").exists())
        
        # Verificar algunas categorías de ingreso específicas
        self.assertTrue(cats_res1.filter(codigo="CONTROL", tipo="INGRESO").exists())
        self.assertTrue(cats_res1.filter(codigo="MULTA", tipo="INGRESO").exists())

    def test_gasto_form_filtra_categorias_activas(self):
        """Verifica que GastoForm cargue dinámicamente y solo las categorías de tipo GASTO activas de ese residencial."""
        # Inicialmente todas están activas. Desactivemos una en el residencial 1
        cat_nomina = Categoria.objects.get(residencial=self.res1, codigo="NOMINA", tipo="GASTO")
        cat_nomina.activo = False
        cat_nomina.save()
        
        # Instanciar el formulario para el administrador del residencial 1
        form1 = GastoForm(user=self.admin1)
        choices_res1 = dict(form1.fields['categoria'].choices)
        
        # 'NOMINA' no debe aparecer en choices de residencial 1
        self.assertNotIn("NOMINA", choices_res1)
        # Pero 'COMPRAS_GAS' (que sigue activa) sí debe aparecer
        self.assertIn("COMPRAS_GAS", choices_res1)
        
        # Instanciar el formulario para el administrador del residencial 2
        form2 = GastoForm(user=self.admin2)
        choices_res2 = dict(form2.fields['categoria'].choices)
        
        # 'NOMINA' sí debe estar en choices de residencial 2 ya que allí sigue activa
        self.assertIn("NOMINA", choices_res2)

    def test_ingreso_extra_form_filtra_categorias_activas(self):
        """Verifica que IngresoExtraForm cargue dinámicamente y solo las categorías de tipo INGRESO activas."""
        # Desactivemos una categoría de ingreso en el residencial 1
        cat_multa = Categoria.objects.get(residencial=self.res1, codigo="MULTA", tipo="INGRESO")
        cat_multa.activo = False
        cat_multa.save()
        
        form1 = IngresoExtraForm(admin_user=self.admin1)
        choices_res1 = dict(form1.fields['categoria'].choices)
        
        # 'MULTA' no debe aparecer en choices del residencial 1
        self.assertNotIn("MULTA", choices_res1)
        self.assertIn("CONTROL", choices_res1)
        
        form2 = IngresoExtraForm(admin_user=self.admin2)
        choices_res2 = dict(form2.fields['categoria'].choices)
        
        # 'MULTA' sí debe estar activo en choices del residencial 2
        self.assertIn("MULTA", choices_res2)

    def test_creacion_categoria_personalizada(self):
        """Verifica que se puedan crear categorías de forma personalizada y sean independientes."""
        # Agregar categoría personalizada en residencial 1
        nueva_cat = Categoria.objects.create(
            residencial=self.res1,
            nombre="Mantenimiento Elevador B",
            codigo="MANTENIMIENTO_ELEVADOR_B",
            tipo="GASTO",
            activo=True
        )
        
        form1 = GastoForm(user=self.admin1)
        choices_res1 = dict(form1.fields['categoria'].choices)
        self.assertIn("MANTENIMIENTO_ELEVADOR_B", choices_res1)
        self.assertEqual(choices_res1["MANTENIMIENTO_ELEVADOR_B"], "Mantenimiento Elevador B")
        
        form2 = GastoForm(user=self.admin2)
        choices_res2 = dict(form2.fields['categoria'].choices)
        self.assertNotIn("MANTENIMIENTO_ELEVADOR_B", choices_res2)

    def test_eliminar_lectura_gas_y_factura(self):
        """Verifica que un administrador pueda eliminar una lectura de gas errónea y su factura asociada."""
        from core.models import LecturaGas, Factura
        from decimal import Decimal

        # Crear residente y asignarle el apto1
        residente = Usuario.objects.create_user(
            username="residente1",
            password="password123",
            rol="RESIDENTE",
            residencial=self.res1,
            apartamento=self.apto1
        )
        
        # Crear factura de gas errónea y su lectura
        factura = Factura.objects.create(
            residencial=self.res1,
            usuario=residente,
            tipo='GAS',
            concepto='Gas Erróneo',
            monto=Decimal('500.00'),
            fecha_vencimiento='2026-12-31',
            saldo_pendiente=Decimal('500.00')
        )
        lectura = LecturaGas.objects.create(
            residencial=self.res1,
            apartamento=self.apto1,
            lectura_anterior=Decimal('10.000'),
            lectura_actual=Decimal('500.000'),
            precio_galon_mes=Decimal('150.00'),
            factura_generada=factura
        )

        # Iniciar sesión como admin1
        self.client.login(username='admin1', password='password123')
        
        # Ejecutar la eliminación
        response = self.client.get(f'/facturacion/gas/eliminar-lectura/{lectura.id}/', follow=True)
        self.assertEqual(response.status_code, 200)
        
        # Verificar que la lectura y factura hayan sido eliminadas
        self.assertFalse(LecturaGas.objects.filter(id=lectura.id).exists())
        self.assertFalse(Factura.objects.filter(id=factura.id).exists())

    def test_estado_cuenta_residente_privacidad(self):
        residente1 = Usuario.objects.create_user(
            username="residente1",
            password="password123",
            rol="RESIDENTE",
            residencial=self.res1
        )
        # Iniciar sesión como residente1
        self.client.login(username='residente1', password='password123')
        
        # Intentar acceder al estado de cuenta pasando el id de otro usuario (admin1)
        response = self.client.get(f'/reportes/estado-cuenta/?usuario_id={self.admin1.id}')
        self.assertEqual(response.status_code, 200)
        
        # Verificar que la respuesta contiene el usuario residente1 y NO admin1
        self.assertEqual(response.context['vecino_seleccionado'], residente1)
        self.assertIsNone(response.context['vecinos'])

    def test_reporte_matriz_cobros(self):
        self.client.login(username='admin1', password='password123')
        response = self.client.get('/reportes/matriz-cobros/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('matriz_datos', response.context)
        self.assertIn('totales_meses', response.context)


class AumentoCuotaProgramadoTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from django.utils import timezone
        self.Decimal = Decimal
        self.hoy = timezone.now().date()
        # Calcular mes futuro (2 meses adelante para evitar bordes de fin de año)
        anio_fut = self.hoy.year + (1 if self.hoy.month > 10 else 0)
        mes_fut = ((self.hoy.month + 1) % 12) + 1
        self.mes_futuro = self.hoy.replace(year=anio_fut, month=mes_fut, day=1)
        self.mes_futuro_str = self.mes_futuro.strftime('%Y-%m')

        self.res1 = Residencial.objects.create(
            nombre="Residencial Uno",
            direccion="Calle A",
            dia_corte=1,
            dias_gracia=15,
            porcentaje_mora=Decimal('5.00')
        )
        self.res2 = Residencial.objects.create(
            nombre="Residencial Dos",
            direccion="Calle B",
            dia_corte=1,
            dias_gracia=15,
            porcentaje_mora=Decimal('5.00')
        )
        self.admin1 = Usuario.objects.create_user(
            username="admin_r1", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin_r2", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res2
        )
        self.apto1 = Apartamento.objects.create(residencial=self.res1, numero="A-101", monto_cuota=Decimal('1000.00'))
        self.apto2 = Apartamento.objects.create(residencial=self.res1, numero="A-102", monto_cuota=Decimal('2000.00'))
        self.apto_r2 = Apartamento.objects.create(residencial=self.res2, numero="B-201", monto_cuota=Decimal('3000.00'))

        self.residente1 = Usuario.objects.create_user(
            username="res_a1", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto1
        )
        self.residente2 = Usuario.objects.create_user(
            username="res_a2", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto2
        )

    def test_permisos_y_aislamiento_multitenant(self):
        from core.models import AumentoCuotaProgramado
        self.client.login(username='res_a1', password='password123')
        resp_residente = self.client.get('/finanzas/aumentos-cuota/')
        self.assertRedirects(resp_residente, '/dashboard/')

        aumento = AumentoCuotaProgramado.objects.create(
            residencial=self.res1,
            alcance='TODOS',
            tipo_aumento='AUMENTO_FIJO',
            valor=self.Decimal('100.00'),
            mes_vigencia=self.mes_futuro,
            programado_por=self.admin1
        )

        self.client.login(username='admin_r2', password='password123')
        resp_edit = self.client.get(f'/finanzas/aumentos-cuota/editar/{aumento.id}/')
        self.assertEqual(resp_edit.status_code, 404)
        resp_cancel = self.client.post(f'/finanzas/aumentos-cuota/cancelar/{aumento.id}/')
        self.assertEqual(resp_cancel.status_code, 404)

    def test_programar_no_altera_cuota_actual_ni_facturas_previas(self):
        from core.models import AumentoCuotaProgramado, Factura, Bitacora
        factura_previa = Factura.objects.create(
            residencial=self.res1,
            usuario=self.residente1,
            tipo='CUOTA',
            concepto='Mantenimiento previo',
            monto=self.Decimal('1000.00'),
            fecha_vencimiento=self.hoy,
            saldo_pendiente=self.Decimal('1000.00')
        )

        self.client.login(username='admin_r1', password='password123')
        resp = self.client.post('/finanzas/aumentos-cuota/', {
            'alcance': 'SELECCION',
            'apartamentos': [self.apto1.id],
            'tipo_aumento': 'PORCENTAJE',
            'valor': '10.00',
            'mes_vigencia': self.mes_futuro_str,
            'motivo': 'Ajuste anual'
        }, follow=True)
        self.assertEqual(resp.status_code, 200)

        self.apto1.refresh_from_db()
        self.apto2.refresh_from_db()
        factura_previa.refresh_from_db()
        self.assertEqual(self.apto1.monto_cuota, self.Decimal('1000.00'))
        self.assertEqual(self.apto2.monto_cuota, self.Decimal('2000.00'))
        self.assertEqual(factura_previa.monto, self.Decimal('1000.00'))

        aumento = AumentoCuotaProgramado.objects.get(residencial=self.res1)
        self.assertEqual(aumento.estado, 'PROGRAMADO')
        self.assertEqual(aumento.detalles.count(), 1)
        det = aumento.detalles.first()
        self.assertEqual(det.cuota_anterior, self.Decimal('1000.00'))
        self.assertEqual(det.cuota_nueva, self.Decimal('1100.00'))
        self.assertTrue(Bitacora.objects.filter(residencial=self.res1, modulo='FINANZAS').exists())

    def test_aplicacion_manual_en_mes_vigencia_y_no_duplicidad(self):
        from unittest.mock import patch
        from datetime import datetime
        from django.utils import timezone
        from core.models import AumentoCuotaProgramado, DetalleAumentoCuota, Factura

        aumento = AumentoCuotaProgramado.objects.create(
            residencial=self.res1,
            alcance='TODOS',
            tipo_aumento='AUMENTO_FIJO',
            valor=self.Decimal('250.00'),
            mes_vigencia=self.mes_futuro,
            programado_por=self.admin1
        )
        DetalleAumentoCuota.objects.create(
            aumento=aumento, apartamento=self.apto1,
            cuota_anterior=self.Decimal('1000.00'), cuota_nueva=self.Decimal('1250.00')
        )
        DetalleAumentoCuota.objects.create(
            aumento=aumento, apartamento=self.apto2,
            cuota_anterior=self.Decimal('2000.00'), cuota_nueva=self.Decimal('2250.00')
        )

        # Generar cuotas en el mes actual (antes de mes_futuro) no debe aplicar el aumento
        self.assertTrue(self.client.login(username='admin_r1', password='password123'))
        self.client.get('/facturacion/generar-cuotas/')
        self.apto1.refresh_from_db()
        aumento.refresh_from_db()
        self.assertEqual(self.apto1.monto_cuota, self.Decimal('1000.00'))
        self.assertEqual(aumento.estado, 'PROGRAMADO')

        # Simular llegada del mes futuro y ejecutar generación manual
        fecha_futura_dt = timezone.make_aware(datetime(self.mes_futuro.year, self.mes_futuro.month, 5, 10, 0))
        with patch('django.utils.timezone.now', return_value=fecha_futura_dt):
            self.assertTrue(self.client.login(username='admin_r1', password='password123'))
            resp1 = self.client.get('/facturacion/generar-cuotas/')
            self.assertRedirects(resp1, '/dashboard/', fetch_redirect_response=False)
            # Segunda ejecución en el mismo mes no debe duplicar ni volver a aumentar
            self.client.get('/facturacion/generar-cuotas/')

        self.apto1.refresh_from_db()
        self.apto2.refresh_from_db()
        aumento.refresh_from_db()
        self.assertEqual(self.apto1.monto_cuota, self.Decimal('1250.00'))
        self.assertEqual(self.apto2.monto_cuota, self.Decimal('2250.00'))
        self.assertEqual(aumento.estado, 'APLICADO')
        self.assertIsNotNone(aumento.fecha_aplicacion)

        fact_futuras = Factura.objects.filter(
            residencial=self.res1, usuario=self.residente1, tipo='CUOTA', monto=self.Decimal('1250.00')
        )
        self.assertEqual(fact_futuras.count(), 1)

    def test_aplicacion_robot_cobrador_y_no_duplicidad(self):
        from unittest.mock import patch
        from datetime import datetime
        from django.utils import timezone
        from django.core.management import call_command
        from core.models import AumentoCuotaProgramado, DetalleAumentoCuota, Factura

        aumento = AumentoCuotaProgramado.objects.create(
            residencial=self.res1,
            alcance='SELECCION',
            tipo_aumento='MONTO_NUEVO',
            valor=self.Decimal('1800.00'),
            mes_vigencia=self.mes_futuro,
            programado_por=self.admin1
        )
        DetalleAumentoCuota.objects.create(
            aumento=aumento, apartamento=self.apto1,
            cuota_anterior=self.Decimal('1000.00'), cuota_nueva=self.Decimal('1800.00')
        )

        # El día de corte del res1 es 1
        fecha_corte_futuro = timezone.make_aware(datetime(self.mes_futuro.year, self.mes_futuro.month, 1, 8, 0))
        with patch('django.utils.timezone.now', return_value=fecha_corte_futuro):
            call_command('robot_cobrador')
            call_command('robot_cobrador')

        self.apto1.refresh_from_db()
        aumento.refresh_from_db()
        self.assertEqual(self.apto1.monto_cuota, self.Decimal('1800.00'))
        self.assertEqual(aumento.estado, 'APLICADO')
        self.assertEqual(
            Factura.objects.filter(residencial=self.res1, usuario=self.residente1, monto=self.Decimal('1800.00')).count(),
            1
        )

    def test_editar_y_cancelar_solo_cuando_programado(self):
        from core.models import AumentoCuotaProgramado, DetalleAumentoCuota
        aumento = AumentoCuotaProgramado.objects.create(
            residencial=self.res1,
            alcance='TODOS',
            tipo_aumento='AUMENTO_FIJO',
            valor=self.Decimal('100.00'),
            mes_vigencia=self.mes_futuro,
            programado_por=self.admin1
        )
        DetalleAumentoCuota.objects.create(
            aumento=aumento, apartamento=self.apto1,
            cuota_anterior=self.Decimal('1000.00'), cuota_nueva=self.Decimal('1100.00')
        )

        self.client.login(username='admin_r1', password='password123')
        # Editar
        resp_edit = self.client.post(f'/finanzas/aumentos-cuota/editar/{aumento.id}/', {
            'alcance': 'SELECCION',
            'apartamentos': [self.apto2.id],
            'tipo_aumento': 'AUMENTO_FIJO',
            'valor': '300.00',
            'mes_vigencia': self.mes_futuro_str,
            'motivo': 'Editado'
        }, follow=True)
        self.assertEqual(resp_edit.status_code, 200)
        aumento.refresh_from_db()
        self.assertEqual(aumento.valor, self.Decimal('300.00'))
        self.assertEqual(aumento.detalles.count(), 1)
        self.assertEqual(aumento.detalles.first().apartamento, self.apto2)

        # Cancelar
        self.client.post(f'/finanzas/aumentos-cuota/cancelar/{aumento.id}/', follow=True)
        aumento.refresh_from_db()
        self.assertEqual(aumento.estado, 'CANCELADO')
        self.assertEqual(aumento.detalles.first().estado, 'CANCELADO')

        # No se puede editar una vez cancelado
        resp_edit_cancelado = self.client.post(f'/finanzas/aumentos-cuota/editar/{aumento.id}/', {
            'alcance': 'TODOS',
            'tipo_aumento': 'AUMENTO_FIJO',
            'valor': '500.00',
            'mes_vigencia': self.mes_futuro_str,
        }, follow=True)
        self.assertEqual(resp_edit_cancelado.status_code, 200)
        aumento.refresh_from_db()
        self.assertEqual(aumento.valor, self.Decimal('300.00'))


class FacturacionSaaSTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from datetime import timedelta
        from django.utils import timezone
        from core.models import PlanSuscripcion, SuscripcionResidencial

        self.Decimal = Decimal
        self.hoy = timezone.now().date()
        self.periodo_actual_str = self.hoy.strftime('%Y-%m')

        self.plan = PlanSuscripcion.objects.create(
            nombre="Plan Pro",
            precio_por_apartamento=Decimal('10.00'),
            precio_usuario_extra=Decimal('5.00'),
            precio_modulo_seguridad=Decimal('15.00'),
            dias_prueba_default=30,
            activo=True
        )

        self.res_activa = Residencial.objects.create(nombre="Res Activa", direccion="Dir 1", modulo_seguridad_activo=True)
        self.res_prueba = Residencial.objects.create(nombre="Res Prueba", direccion="Dir 2")
        self.res_suspendida = Residencial.objects.create(nombre="Res Suspendida", direccion="Dir 3")
        self.res_cancelada = Residencial.objects.create(nombre="Res Cancelada", direccion="Dir 4")

        Apartamento.objects.create(residencial=self.res_activa, numero="101", monto_cuota=Decimal('1000.00'))
        Apartamento.objects.create(residencial=self.res_activa, numero="102", monto_cuota=Decimal('1000.00'))
        Apartamento.objects.create(residencial=self.res_prueba, numero="201", monto_cuota=Decimal('1000.00'))

        self.sub_activa = SuscripcionResidencial.objects.create(
            residencial=self.res_activa, plan=self.plan, estado='ACTIVA',
            fecha_vencimiento_licencia=self.hoy + timedelta(days=30)
        )
        self.sub_prueba = SuscripcionResidencial.objects.create(
            residencial=self.res_prueba, plan=self.plan, estado='PRUEBA',
            fecha_vencimiento_licencia=self.hoy + timedelta(days=15)
        )
        self.sub_suspendida = SuscripcionResidencial.objects.create(
            residencial=self.res_suspendida, plan=self.plan, estado='SUSPENDIDA',
            fecha_vencimiento_licencia=self.hoy - timedelta(days=5)
        )
        self.sub_cancelada = SuscripcionResidencial.objects.create(
            residencial=self.res_cancelada, plan=self.plan, estado='CANCELADA',
            fecha_vencimiento_licencia=self.hoy - timedelta(days=10)
        )

        self.superadmin_rol = Usuario.objects.create_user(
            username="super_rol", password="password123", rol="SUPERADMIN", is_superuser=False
        )
        self.superuser_flag = Usuario.objects.create_user(
            username="super_flag", password="password123", rol="RESIDENTE", is_superuser=True
        )
        self.admin_activa = Usuario.objects.create_user(
            username="admin_act", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res_activa
        )
        self.admin_prueba = Usuario.objects.create_user(
            username="admin_pru", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res_prueba
        )
        self.residente = Usuario.objects.create_user(
            username="res_usu", password="password123", rol="RESIDENTE", residencial=self.res_activa
        )

    def test_permisos_superadmin_unificados(self):
        # Ambos (rol SUPERADMIN sin is_superuser y is_superuser sin rol SUPERADMIN) deben acceder sin bucle
        for username in ('super_rol', 'super_flag'):
            self.client.login(username=username, password='password123')
            self.assertEqual(self.client.get('/saas/dashboard/').status_code, 200)
            self.assertEqual(self.client.get('/saas/usuarios/').status_code, 200)
            self.assertEqual(self.client.get('/saas/facturacion/').status_code, 200)

        # ADMIN_RESIDENCIAL no puede acceder al panel SaaS
        self.client.login(username='admin_act', password='password123')
        self.assertRedirects(
            self.client.get('/saas/dashboard/'),
            '/dashboard/?next=/saas/dashboard/',
            fetch_redirect_response=False
        )

    def test_comando_generar_facturas_saas_solo_activas_y_sin_duplicados(self):
        from django.core.management import call_command
        from core.models import FacturaSaaS, Bitacora

        call_command('generar_facturas_saas')
        # 2 aptos * $10 + $15 módulo seguridad = $35.00
        self.assertEqual(FacturaSaaS.objects.count(), 1)
        fac = FacturaSaaS.objects.first()
        self.assertEqual(fac.residencial, self.res_activa)
        self.assertEqual(fac.monto, self.Decimal('35.00'))
        self.assertEqual(fac.estado, 'PENDIENTE')
        self.assertTrue(Bitacora.objects.filter(residencial=self.res_activa, modulo='SAAS').exists())

        # Segunda ejecución en el mismo período no debe duplicar
        call_command('generar_facturas_saas')
        self.assertEqual(FacturaSaaS.objects.count(), 1)

    def test_generacion_manual_y_validaciones(self):
        from core.models import FacturaSaaS
        self.client.login(username='super_rol', password='password123')

        # No debe facturar suscripción en PRUEBA, SUSPENDIDA ni CANCELADA
        for res in (self.res_prueba, self.res_suspendida, self.res_cancelada):
            self.client.post(f'/saas/cliente/{res.id}/generar-factura/', {
                'periodo': self.periodo_actual_str,
                'fecha_vencimiento': self.hoy.strftime('%Y-%m-%d'),
                'monto': '25.00',
            })
        self.assertEqual(FacturaSaaS.objects.count(), 0)

        # Sí factura suscripción ACTIVA
        self.client.post(f'/saas/cliente/{self.res_activa.id}/generar-factura/', {
            'periodo': self.periodo_actual_str,
            'fecha_vencimiento': self.hoy.strftime('%Y-%m-%d'),
            'monto': '35.00',
            'concepto': 'Mensualidad Diciembre'
        })
        self.assertEqual(FacturaSaaS.objects.count(), 1)

        # No duplica en el mismo período
        self.client.post(f'/saas/cliente/{self.res_activa.id}/generar-factura/', {
            'periodo': self.periodo_actual_str,
            'fecha_vencimiento': self.hoy.strftime('%Y-%m-%d'),
            'monto': '35.00',
        })
        self.assertEqual(FacturaSaaS.objects.count(), 1)

    def test_marcar_pagada_anular_y_vista_admin_residencial(self):
        from core.models import FacturaSaaS, Bitacora
        fac = FacturaSaaS.objects.create(
            residencial=self.res_activa,
            suscripcion=self.sub_activa,
            concepto='Factura 1',
            periodo=self.hoy.replace(day=1),
            monto=self.Decimal('35.00'),
            fecha_vencimiento=self.hoy,
            estado='PENDIENTE'
        )
        fac_otra = FacturaSaaS.objects.create(
            residencial=self.res_prueba,
            suscripcion=self.sub_prueba,
            concepto='Factura Otro',
            periodo=self.hoy.replace(day=1),
            monto=self.Decimal('10.00'),
            fecha_vencimiento=self.hoy,
            estado='PENDIENTE'
        )

        # ADMIN_RESIDENCIAL solo ve las de su residencial
        self.client.login(username='admin_act', password='password123')
        resp_admin = self.client.get('/finanzas/mi-suscripcion/')
        self.assertEqual(resp_admin.status_code, 200)
        self.assertIn(fac, resp_admin.context['facturas'])
        self.assertNotIn(fac_otra, resp_admin.context['facturas'])

        # RESIDENTE no puede ver facturas SaaS
        self.client.login(username='res_usu', password='password123')
        self.assertRedirects(self.client.get('/finanzas/mi-suscripcion/'), '/dashboard/', fetch_redirect_response=False)

        # SUPERADMIN marca pagada la primera y anula la segunda
        self.client.login(username='super_rol', password='password123')
        self.client.post(f'/saas/facturacion/pagar/{fac.id}/', {'next': 'facturacion_b2b'})
        fac.refresh_from_db()
        self.assertEqual(fac.estado, 'PAGADA')
        self.assertIsNotNone(fac.fecha_pago)

        # No debe permitir anular una factura ya PAGADA
        self.client.post(f'/saas/facturacion/anular/{fac.id}/', {'next': 'facturacion_b2b'})
        fac.refresh_from_db()
        self.assertEqual(fac.estado, 'PAGADA')

        # Anular factura PENDIENTE
        self.client.post(f'/saas/facturacion/anular/{fac_otra.id}/', {'next': 'facturacion_b2b'})
        fac_otra.refresh_from_db()
        self.assertEqual(fac_otra.estado, 'CANCELADA')
        self.assertTrue(Bitacora.objects.filter(residencial=self.res_activa, modulo='SAAS').exists())

    def test_robot_cobrador_ejecuta_facturacion_saas_sin_duplicar(self):
        from django.core.management import call_command
        from core.models import FacturaSaaS

        call_command('robot_cobrador')
        call_command('robot_cobrador')

        self.assertEqual(FacturaSaaS.objects.filter(residencial=self.res_activa).count(), 1)
        self.assertEqual(FacturaSaaS.objects.filter(residencial=self.res_prueba).count(), 0)


class AmonestacionTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from datetime import timedelta
        from django.utils import timezone
        from core.models import AreaSocial

        self.Decimal = Decimal
        self.hoy = timezone.now().date()
        self.timedelta = timedelta

        self.res1 = Residencial.objects.create(
            nombre="Res Amonestaciones",
            direccion="Calle 1",
            dias_minimos_anticipacion=0,
            dias_maximos_anticipacion=60,
            porcentaje_mora=Decimal('10.00')
        )
        self.res2 = Residencial.objects.create(nombre="Otro Res", direccion="Calle 2")

        self.apto1 = Apartamento.objects.create(residencial=self.res1, numero="101", monto_cuota=Decimal('1000.00'))
        self.area = AreaSocial.objects.create(residencial=self.res1, nombre="Gazebo", capacidad=20)

        self.admin1 = Usuario.objects.create_user(
            username="admin_am1", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin_am2", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res2
        )
        self.residente1 = Usuario.objects.create_user(
            username="res_am1", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto1
        )
        self.residente2 = Usuario.objects.create_user(
            username="res_am2", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto1
        )

    def test_permisos_y_aislamiento_amonestaciones(self):
        from core.models import Amonestacion
        self.client.login(username='res_am1', password='password123')
        self.assertRedirects(self.client.get('/amonestaciones/'), '/dashboard/')

        aum = Amonestacion.objects.create(
            residencial=self.res1, apartamento=self.apto1, tipo='MONETARIA',
            motivo='Ruido', fecha=self.hoy, monto=self.Decimal('500.00'), creado_por=self.admin1
        )
        self.client.login(username='admin_am2', password='password123')
        resp = self.client.post(f'/amonestaciones/anular/{aum.id}/', {'motivo_anulacion': 'Test'})
        self.assertEqual(resp.status_code, 404)

    def test_amonestacion_monetaria_visible_integrada_y_sin_mora(self):
        from core.models import Amonestacion, Factura, Bitacora
        from django.core.management import call_command

        self.client.login(username='admin_am1', password='password123')
        self.client.post('/amonestaciones/', {
            'apartamento': self.apto1.id,
            'tipo': 'MONETARIA',
            'fecha': (self.hoy - self.timedelta(days=10)).strftime('%Y-%m-%d'),
            'motivo': 'Basura fuera de horario',
            'monto': '500.00',
        }, follow=True)

        aum = Amonestacion.objects.get(apartamento=self.apto1)
        self.assertIsNotNone(aum.factura_generada)
        self.assertEqual(aum.factura_generada.tipo, 'AMONESTACION')

        # Ambos usuarios del apartamento ven la amonestación en su dashboard
        for username in ('res_am1', 'res_am2'):
            self.client.login(username=username, password='password123')
            resp = self.client.get('/dashboard/')
            self.assertContains(resp, 'Amonestación')
            self.assertIn(aum.factura_generada, resp.context['mis_facturas'])

        # No recibe mora ni por aplicar_moras ni por robot_cobrador
        self.client.login(username='admin_am1', password='password123')
        self.client.get('/aplicar-moras/')
        call_command('robot_cobrador')
        aum.factura_generada.refresh_from_db()
        self.assertEqual(aum.factura_generada.monto, self.Decimal('500.00'))

        # Se integra con el pago normal (registrar_pago -> procesar_pago_fifo)
        self.client.post(f'/finanzas/pagar/{aum.factura_generada.id}/', {'monto_pagado': '500.00'})
        aum.factura_generada.refresh_from_db()
        self.assertEqual(aum.factura_generada.estado, 'PAGADO')
        self.assertTrue(Bitacora.objects.filter(residencial=self.res1, modulo='FINANZAS/AMONESTACIONES').exists())

    def test_suspension_bloquea_reservas_avisa_conflictos_y_permite_anular(self):
        from core.models import Amonestacion, Reserva
        # Reserva aprobada previa dentro del período de suspensión
        reserva_previa = Reserva.objects.create(
            residencial=self.res1,
            usuario=self.residente1,
            area_social=self.area,
            fecha_solicitud=self.hoy + self.timedelta(days=2),
            hora_inicio='10:00',
            hora_fin='12:00',
            estado='APROBADA'
        )

        self.client.login(username='admin_am1', password='password123')
        fin_susp = self.hoy + self.timedelta(days=5)
        resp_create = self.client.post('/amonestaciones/', {
            'apartamento': self.apto1.id,
            'tipo': 'SUSPENSION',
            'fecha': self.hoy.strftime('%Y-%m-%d'),
            'motivo': 'Uso indebido de piscina',
            'fecha_inicio_suspension': self.hoy.strftime('%Y-%m-%d'),
            'fecha_fin_suspension': fin_susp.strftime('%Y-%m-%d'),
        }, follow=True)
        # Debe avisar al administrador de la reserva aprobada en conflicto, sin borrarla
        self.assertContains(resp_create, 'APROBADA(S) en ese período')
        self.assertTrue(Reserva.objects.filter(id=reserva_previa.id, estado='APROBADA').exists())

        # El residente2 (mismo apto) ve "Suspendido hasta [fecha]" y no puede reservar
        self.client.login(username='res_am2', password='password123')
        resp_dash = self.client.get('/dashboard/')
        self.assertContains(resp_dash, f"Suspendido hasta {fin_susp.strftime('%d/%m/%Y')}")

        resp_get_res = self.client.get('/reservar/')
        self.assertRedirects(resp_get_res, '/dashboard/')
        resp_post_res = self.client.post('/reservar/', {
            'area_social': self.area.id,
            'fecha_solicitud': (self.hoy + self.timedelta(days=3)).strftime('%Y-%m-%d'),
            'hora_inicio': '10:00',
            'hora_fin': '12:00',
        })
        self.assertRedirects(resp_post_res, '/dashboard/')
        self.assertEqual(Reserva.objects.count(), 1)

        # Anular con motivo levanta la suspensión
        aum = Amonestacion.objects.get(apartamento=self.apto1)
        self.client.login(username='admin_am1', password='password123')
        self.client.post(f'/amonestaciones/anular/{aum.id}/', {'motivo_anulacion': 'Disculpa aceptada'})
        aum.refresh_from_db()
        self.assertEqual(aum.estado, 'ANULADA')
        self.assertEqual(aum.motivo_anulacion, 'Disculpa aceptada')

        # Ahora el residente2 sí puede acceder a /reservar/
        self.client.login(username='res_am2', password='password123')
        self.assertEqual(self.client.get('/reservar/').status_code, 200)


class RecordatoriosYPermisosFinanzasTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from django.utils import timezone

        self.Decimal = Decimal
        self.hoy = timezone.now().date()

        self.res1 = Residencial.objects.create(nombre="Res Rec 1", direccion="Dir 1")
        self.res2 = Residencial.objects.create(nombre="Res Rec 2", direccion="Dir 2")

        self.apto1 = Apartamento.objects.create(residencial=self.res1, numero="101", monto_cuota=Decimal('1500.00'))
        self.apto2 = Apartamento.objects.create(residencial=self.res1, numero="102", monto_cuota=Decimal('2000.00'))
        self.apto_r2 = Apartamento.objects.create(residencial=self.res2, numero="999", monto_cuota=Decimal('3000.00'))

        self.admin1 = Usuario.objects.create_user(
            username="admin_rec1", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin_rec2", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res2
        )
        self.res1_u1 = Usuario.objects.create_user(
            username="res_rec1", password="password123", rol="RESIDENTE",
            first_name="Juan", last_name="Perez", telefono="809-555-1234",
            residencial=self.res1, apartamento=self.apto1
        )
        self.res1_u2 = Usuario.objects.create_user(
            username="res_rec2", password="password123", rol="RESIDENTE",
            first_name="Maria", last_name="Lopez", telefono="",
            residencial=self.res1, apartamento=self.apto2
        )
        self.res2_u1 = Usuario.objects.create_user(
            username="res_r2", password="password123", rol="RESIDENTE",
            residencial=self.res2, apartamento=self.apto_r2
        )

    def test_restriccion_rol_registrar_pago_e_ingreso_extraordinario(self):
        from core.models import Factura, IngresoExtraordinario
        fac = Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u1, tipo='CUOTA',
            concepto='Cuota prueba', monto=self.Decimal('1500.00'),
            fecha_vencimiento=self.hoy, saldo_pendiente=self.Decimal('1500.00')
        )

        # RESIDENTE bloqueado en registrar_pago
        self.client.login(username='res_rec1', password='password123')
        resp_pago = self.client.post(f'/finanzas/pagar/{fac.id}/', {'monto_pagado': '1500.00'})
        self.assertRedirects(resp_pago, '/dashboard/')
        fac.refresh_from_db()
        self.assertEqual(fac.estado, 'PENDIENTE')

        # RESIDENTE bloqueado en registrar_ingreso_extraordinario
        self.assertRedirects(self.client.get('/ingresos-extra/nuevo/'), '/dashboard/')
        self.client.post('/ingresos-extra/nuevo/', {
            'Apartamento': self.apto1.id,
            'categoria': 'OTROS',
            'concepto_detalle': 'Intento no autorizado',
            'monto': '100.00',
        })
        self.assertEqual(IngresoExtraordinario.objects.count(), 0)

        # Admin de otro residencial no puede pagar factura ajena
        self.client.login(username='admin_rec2', password='password123')
        self.assertEqual(
            self.client.post(f'/finanzas/pagar/{fac.id}/', {'monto_pagado': '1500.00'}).status_code,
            404
        )

    def test_recordatorios_pago_mantenimiento(self):
        from core.models import Factura, Bitacora
        Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u1, tipo='CUOTA',
            concepto='Mantenimiento 1', monto=self.Decimal('1500.00'),
            fecha_vencimiento=self.hoy, saldo_pendiente=self.Decimal('1500.00')
        )
        # Deuda en otro residencial no debe aparecer
        Factura.objects.create(
            residencial=self.res2, usuario=self.res2_u1, tipo='CUOTA',
            concepto='Mantenimiento otro', monto=self.Decimal('3000.00'),
            fecha_vencimiento=self.hoy, saldo_pendiente=self.Decimal('3000.00')
        )
        # Deuda de GAS no debe sumarse en recordatorio de mantenimiento
        Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u2, tipo='GAS',
            concepto='Gas 102', monto=self.Decimal('800.00'),
            fecha_vencimiento=self.hoy, saldo_pendiente=self.Decimal('800.00')
        )

        # RESIDENTE no puede acceder
        self.client.login(username='res_rec1', password='password123')
        self.assertRedirects(self.client.get('/finanzas/recordatorios-pago/'), '/dashboard/')

        # ADMIN_RESIDENCIAL ve solo apto1 con deuda de mantenimiento
        self.client.login(username='admin_rec1', password='password123')
        resp_get = self.client.get('/finanzas/recordatorios-pago/')
        self.assertEqual(resp_get.status_code, 200)
        recs = resp_get.context['recordatorios']
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]['apartamento'], self.apto1)
        self.assertIn("apartamento 101", recs[0]['mensaje'])
        self.assertIn("RD$1,500.00", recs[0]['mensaje'])
        self.assertNotIn("Juan", recs[0]['mensaje'])
        self.assertTrue(recs[0]['wa_url'].startswith("https://wa.me/8095551234?text="))

        # Edición de plantilla vía POST y registro en Bitácora
        resp_post = self.client.post('/finanzas/recordatorios-pago/', {
            'apartamentos': [str(self.apto1.id)],
            'plantilla_mensaje': 'Aviso Apto {apartamento}: deuda pendiente RD${monto}.',
        })
        self.assertEqual(resp_post.status_code, 200)
        self.assertContains(resp_post, 'Aviso Apto 101: deuda pendiente RD$1,500.00.')
        self.assertTrue(Bitacora.objects.filter(residencial=self.res1, modulo='FINANZAS').exists())


class GestionMoraTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from datetime import date
        from django.utils import timezone

        self.Decimal = Decimal
        self.hoy = timezone.now().date()
        self.mes_oct = date(2026, 10, 1)
        self.mes_nov = date(2026, 11, 1)

        self.res1 = Residencial.objects.create(
            nombre="Res Moras 1", direccion="Dir 1", porcentaje_mora=Decimal('10.00')
        )
        self.res2 = Residencial.objects.create(
            nombre="Res Moras 2", direccion="Dir 2", porcentaje_mora=Decimal('10.00')
        )

        self.apto1 = Apartamento.objects.create(residencial=self.res1, numero="101", monto_cuota=Decimal('1000.00'))
        self.apto2 = Apartamento.objects.create(residencial=self.res1, numero="102", monto_cuota=Decimal('1000.00'))
        self.apto_r2 = Apartamento.objects.create(residencial=self.res2, numero="201", monto_cuota=Decimal('2000.00'))

        self.superadmin = Usuario.objects.create_user(
            username="super_mora", password="password123", rol="SUPERADMIN", is_superuser=False
        )
        self.admin1 = Usuario.objects.create_user(
            username="admin_m1", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin_m2", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res2
        )
        self.res1_u1 = Usuario.objects.create_user(
            username="u_m1", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto1
        )
        self.res1_u2 = Usuario.objects.create_user(
            username="u_m2", password="password123", rol="RESIDENTE", residencial=self.res1, apartamento=self.apto2
        )
        self.res2_u1 = Usuario.objects.create_user(
            username="u_m_r2", password="password123", rol="RESIDENTE", residencial=self.res2, apartamento=self.apto_r2
        )

    def test_permisos_y_aislamiento_entre_residenciales(self):
        from core.models import Factura, GestionMora

        Factura.objects.create(
            residencial=self.res2, usuario=self.res2_u1, tipo='CUOTA',
            concepto='Cuota R2 (+10.00% Mora)', monto=self.Decimal('2200.00'),
            mora_acumulada=self.Decimal('200.00'),
            fecha_emision=self.mes_nov, fecha_vencimiento=self.mes_nov,
            saldo_pendiente=self.Decimal('2200.00')
        )

        # RESIDENTE bloqueado
        self.client.login(username='u_m1', password='password123')
        self.assertRedirects(self.client.get('/finanzas/moras/gestion/'), '/dashboard/')

        # SUPERADMIN puede condonar en res2
        self.client.login(username='super_mora', password='password123')
        resp_super = self.client.post('/finanzas/moras/gestion/', {
            'residencial_id': self.res2.id,
            'tipo': 'CONDONACION',
            'alcance': 'APARTAMENTO',
            'apartamento_id': self.apto_r2.id,
            'mes': '2026-11',
            'motivo': 'Autorización portafolio'
        }, follow=True)
        self.assertEqual(resp_super.status_code, 200)
        gestion_r2 = GestionMora.objects.get(residencial=self.res2)
        self.assertEqual(gestion_r2.rol_ejecutor, 'SUPERADMIN')
        self.assertEqual(gestion_r2.monto_mora_original, self.Decimal('200.00'))
        self.assertEqual(gestion_r2.monto_mora_nuevo, self.Decimal('0.00'))

        # ADMIN_RESIDENCIAL de res1 NO puede actuar sobre apto ni gestión de res2
        self.client.login(username='admin_m1', password='password123')
        resp_ajeno = self.client.post('/finanzas/moras/gestion/', {
            'residencial_id': self.res2.id,
            'tipo': 'CONDONACION',
            'alcance': 'APARTAMENTO',
            'apartamento_id': self.apto_r2.id,
            'mes': '2026-11',
            'motivo': 'Intento cruzado'
        })
        self.assertEqual(resp_ajeno.status_code, 404)

        resp_rev_ajeno = self.client.post(f'/finanzas/moras/revertir/{gestion_r2.id}/', {
            'motivo_reversion': 'Intento cruzado'
        })
        self.assertEqual(resp_rev_ajeno.status_code, 404)

    def test_condonacion_mes_especifico_y_robot_cobrador_no_recalcula(self):
        from core.models import Factura, GestionMora, Bitacora
        from django.core.management import call_command

        fac_oct = Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u1, tipo='CUOTA',
            concepto='Cuota Oct', monto=self.Decimal('1000.00'),
            fecha_emision=self.mes_oct, fecha_vencimiento=self.mes_oct,
            saldo_pendiente=self.Decimal('1000.00')
        )
        fac_nov = Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u1, tipo='CUOTA',
            concepto='Cuota Nov (+10.00% Mora)', monto=self.Decimal('1100.00'),
            mora_acumulada=self.Decimal('100.00'),
            fecha_emision=self.mes_nov, fecha_vencimiento=self.mes_nov,
            saldo_pendiente=self.Decimal('1100.00')
        )

        # ADMIN_RESIDENCIAL condona solo Noviembre para apto1
        self.client.login(username='admin_m1', password='password123')
        self.client.post('/finanzas/moras/gestion/', {
            'tipo': 'CONDONACION',
            'alcance': 'APARTAMENTO',
            'apartamento_id': self.apto1.id,
            'mes': '2026-11',
            'motivo': 'Condonación puntual de noviembre'
        }, follow=True)

        fac_nov.refresh_from_db()
        self.assertEqual(fac_nov.monto, self.Decimal('1000.00'))
        self.assertEqual(fac_nov.mora_acumulada, self.Decimal('0.00'))
        self.assertEqual(fac_nov.saldo_pendiente, self.Decimal('1000.00'))

        # robot_cobrador NO debe regenerar mora en Nov, pero SÍ en Oct
        call_command('robot_cobrador')
        fac_nov.refresh_from_db()
        fac_oct.refresh_from_db()
        self.assertEqual(fac_nov.monto, self.Decimal('1000.00'))
        self.assertEqual(fac_nov.mora_acumulada, self.Decimal('0.00'))
        self.assertEqual(fac_oct.monto, self.Decimal('1100.00'))
        self.assertEqual(fac_oct.mora_acumulada, self.Decimal('100.00'))

        # Reportes y perfil muestran monto vigente
        resp_mor = self.client.get('/reportes/morosidad/')
        self.assertEqual(resp_mor.status_code, 200)
        resp_est = self.client.get(f'/reportes/estado-cuenta/?usuario_id={self.res1_u1.id}')
        self.assertEqual(resp_est.context['total_deuda'], self.Decimal('2100.00'))

        self.assertTrue(
            Bitacora.objects.filter(residencial=self.res1, modulo='FINANZAS/MORAS', accion__icontains='[ADMIN_RESIDENCIAL]').exists()
        )

        # Revertir condonación restaura mora de Noviembre
        gestion = GestionMora.objects.get(apartamento=self.apto1, mes=self.mes_nov)
        self.client.post(f'/finanzas/moras/revertir/{gestion.id}/', {'motivo_reversion': 'Incumplió acuerdo'})
        fac_nov.refresh_from_db()
        gestion.refresh_from_db()
        self.assertEqual(gestion.estado, 'REVERTIDO')
        self.assertEqual(gestion.rol_reversion, 'ADMIN_RESIDENCIAL')
        self.assertEqual(fac_nov.monto, self.Decimal('1100.00'))
        self.assertEqual(fac_nov.mora_acumulada, self.Decimal('100.00'))

    def test_ajuste_por_acuerdo_y_mora_ya_pagada_genera_saldo_favor(self):
        from core.models import Factura, GestionMora
        from core.services import procesar_pago_fifo
        from django.core.management import call_command

        fac = Factura.objects.create(
            residencial=self.res1, usuario=self.res1_u2, tipo='CUOTA',
            concepto='Cuota Nov (+10.00% Mora)', monto=self.Decimal('1100.00'),
            mora_acumulada=self.Decimal('100.00'),
            fecha_emision=self.mes_nov, fecha_vencimiento=self.mes_nov,
            saldo_pendiente=self.Decimal('1100.00')
        )

        # El residente paga toda la factura (1000 cuota + 100 mora = 1100)
        procesar_pago_fifo(self.res1_u2, self.Decimal('1100.00'), 'MANTENIMIENTO')
        fac.refresh_from_db()
        self.assertEqual(fac.estado, 'PAGADO')

        # Se ajusta la mora por acuerdo de 100 a 40 -> diferencia de 60 pasa a saldo_favor_mantenimiento
        self.client.login(username='super_mora', password='password123')
        self.client.post('/finanzas/moras/gestion/', {
            'residencial_id': self.res1.id,
            'tipo': 'AJUSTE',
            'apartamento_id': self.apto2.id,
            'mes': '2026-11',
            'monto_nuevo': '40.00',
            'motivo': 'Acuerdo de pago al 40%'
        }, follow=True)

        fac.refresh_from_db()
        self.res1_u2.refresh_from_db()
        gestion = GestionMora.objects.get(apartamento=self.apto2, mes=self.mes_nov)
        self.assertEqual(fac.monto, self.Decimal('1040.00'))
        self.assertEqual(fac.mora_acumulada, self.Decimal('40.00'))
        self.assertEqual(self.res1_u2.saldo_favor_mantenimiento, self.Decimal('60.00'))
        self.assertEqual(gestion.excedente_saldo_favor, self.Decimal('60.00'))

        # robot_cobrador no recalcula
        call_command('robot_cobrador')
        fac.refresh_from_db()
        self.assertEqual(fac.mora_acumulada, self.Decimal('40.00'))

        # Si se revierte, descuenta el saldo a favor y restaura la mora a 100
        self.client.post(f'/finanzas/moras/revertir/{gestion.id}/', {'motivo_reversion': 'Error de registro'})
        fac.refresh_from_db()
        self.res1_u2.refresh_from_db()
        self.assertEqual(fac.monto, self.Decimal('1100.00'))
        self.assertEqual(fac.mora_acumulada, self.Decimal('100.00'))
        self.assertEqual(self.res1_u2.saldo_favor_mantenimiento, self.Decimal('0.00'))


class RRHHNominaTestCase(TestCase):
    def setUp(self):
        from decimal import Decimal
        from datetime import timedelta
        from django.utils import timezone

        self.Decimal = Decimal
        self.hoy = timezone.now().date()
        self.timedelta = timedelta

        self.res1 = Residencial.objects.create(nombre="Res RRHH 1", direccion="Dir 1")
        self.res2 = Residencial.objects.create(nombre="Res RRHH 2", direccion="Dir 2")

        self.admin1 = Usuario.objects.create_user(
            username="admin_rrhh1", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res1
        )
        self.admin2 = Usuario.objects.create_user(
            username="admin_rrhh2", password="password123", rol="ADMIN_RESIDENCIAL", residencial=self.res2
        )
        self.superadmin = Usuario.objects.create_user(
            username="super_rrhh", password="password123", rol="SUPERADMIN", is_superuser=True, residencial=self.res1
        )
        self.residente = Usuario.objects.create_user(
            username="res_rrhh", password="password123", rol="RESIDENTE", residencial=self.res1
        )

    def test_solo_admin_residencial_y_aislamiento(self):
        from core.models import Empleado
        emp = Empleado.objects.create(
            residencial=self.res1, nombre_completo="Pedro Perez", salario_base=self.Decimal('15000.00')
        )

        # Ni RESIDENTE ni SUPERADMIN pueden entrar a RRHH
        for username in ('res_rrhh', 'super_rrhh'):
            self.client.login(username=username, password='password123')
            self.assertRedirects(
                self.client.get('/rrhh/directorio/'),
                '/dashboard/',
                fetch_redirect_response=False
            )

        # ADMIN_RESIDENCIAL de otro residencial recibe 404
        self.client.login(username='admin_rrhh2', password='password123')
        self.assertEqual(self.client.get(f'/rrhh/editar/{emp.id}/').status_code, 404)
        self.assertEqual(self.client.post(f'/rrhh/baja/{emp.id}/', {'motivo_salida': 'X'}).status_code, 404)
        self.assertEqual(self.client.post(f'/rrhh/eliminar/{emp.id}/').status_code, 404)

    def test_mas_de_tres_volantes_y_reimpresion_sin_limite(self):
        from core.models import Empleado, PagoNomina, Bitacora
        emp = Empleado.objects.create(
            residencial=self.res1, nombre_completo="Ana Gomez", salario_base=self.Decimal('10000.00')
        )

        self.client.login(username='admin_rrhh1', password='password123')
        for i in range(1, 6):
            resp = self.client.post(f'/rrhh/pagar/{emp.id}/', {
                'tipo_pago': 'MENSUAL',
                'periodo': f'Periodo {i}',
                'monto_extra': '0.00',
            })
            ultimo_pago = PagoNomina.objects.filter(empleado=emp).order_by('-id').first()
            self.assertRedirects(resp, f'/rrhh/comprobante/{ultimo_pago.id}/')

        self.assertEqual(PagoNomina.objects.filter(empleado=emp).count(), 5)
        resp_dir = self.client.get('/rrhh/directorio/')
        self.assertContains(resp_dir, 'Periodo 5')
        self.assertContains(resp_dir, 'Ver todos (5)')

        resp_hist = self.client.get(f'/rrhh/historial/{emp.id}/')
        self.assertEqual(resp_hist.status_code, 200)
        for i in range(1, 6):
            self.assertContains(resp_hist, f'Periodo {i}')

        self.assertTrue(Bitacora.objects.filter(residencial=self.res1, modulo='RRHH/NOMINA').count() >= 5)

    def test_temporales_baja_reactivacion_edicion_y_eliminacion(self):
        from core.models import Empleado, PagoNomina, Bitacora
        self.client.login(username='admin_rrhh1', password='password123')

        # 1. Crear empleado temporal por servicio único
        self.client.post('/rrhh/directorio/', {
            'nombre_completo': 'Carlos Temporal',
            'cargo': 'MANTENIMIENTO',
            'tipo_contrato': 'TEMPORAL',
            'salario_base': '5000.00',
            'fecha_contratacion': self.hoy.strftime('%Y-%m-%d'),
            'fecha_inicio_contrato': self.hoy.strftime('%Y-%m-%d'),
            'pago_unico': 'on',
            'activo': 'on',
        })
        emp_temp = Empleado.objects.get(nombre_completo='Carlos Temporal')
        self.assertEqual(emp_temp.tipo_contrato, 'TEMPORAL')
        self.assertTrue(emp_temp.pago_unico)

        # Empleado sin pagos sí puede eliminarse definitivamente
        self.client.post(f'/rrhh/eliminar/{emp_temp.id}/')
        self.assertFalse(Empleado.objects.filter(id=emp_temp.id).exists())

        # 2. Temporal vencido no permite nuevos pagos, pero sí editar
        emp_venc = Empleado.objects.create(
            residencial=self.res1,
            nombre_completo='Luis Vencido',
            salario_base=self.Decimal('8000.00'),
            tipo_contrato='TEMPORAL',
            fecha_inicio_contrato=self.hoy - self.timedelta(days=30),
            fecha_fin_contrato=self.hoy - self.timedelta(days=1),
            activo=True
        )
        self.assertRedirects(self.client.get(f'/rrhh/pagar/{emp_venc.id}/'), '/rrhh/directorio/')

        # 3. Empleado fijo con pago: baja conserva historial, no permite eliminar, reactivar vuelve a habilitar
        emp_fijo = Empleado.objects.create(
            residencial=self.res1, nombre_completo='Marta Fija', salario_base=self.Decimal('12000.00')
        )
        self.client.post(f'/rrhh/pagar/{emp_fijo.id}/', {'tipo_pago': 'MENSUAL', 'periodo': 'Dic 2026'})
        self.assertEqual(PagoNomina.objects.filter(empleado=emp_fijo).count(), 1)

        # Intentar eliminar empleado con pagos debe fallar
        self.client.post(f'/rrhh/eliminar/{emp_fijo.id}/')
        self.assertTrue(Empleado.objects.filter(id=emp_fijo.id).exists())

        # Dar de baja
        self.client.post(f'/rrhh/baja/{emp_fijo.id}/', {
            'fecha_salida': self.hoy.strftime('%Y-%m-%d'),
            'motivo_salida': 'Renuncia voluntaria'
        })
        emp_fijo.refresh_from_db()
        self.assertFalse(emp_fijo.activo)
        self.assertEqual(emp_fijo.motivo_salida, 'Renuncia voluntaria')
        self.assertRedirects(self.client.get(f'/rrhh/pagar/{emp_fijo.id}/'), '/rrhh/directorio/')
        self.assertEqual(self.client.get(f'/rrhh/historial/{emp_fijo.id}/').status_code, 200)

        # Reactivar y editar
        self.client.post(f'/rrhh/reactivar/{emp_fijo.id}/')
        emp_fijo.refresh_from_db()
        self.assertTrue(emp_fijo.activo)
        self.assertEqual(self.client.get(f'/rrhh/pagar/{emp_fijo.id}/').status_code, 200)

        self.client.post(f'/rrhh/editar/{emp_fijo.id}/', {
            'nombre_completo': 'Marta Fija Editada',
            'cargo': 'ADMINISTRATIVO',
            'tipo_contrato': 'FIJO',
            'salario_base': '14000.00',
            'fecha_contratacion': self.hoy.strftime('%Y-%m-%d'),
            'activo': 'on',
        })
        emp_fijo.refresh_from_db()
        self.assertEqual(emp_fijo.nombre_completo, 'Marta Fija Editada')
        self.assertEqual(emp_fijo.salario_base, self.Decimal('14000.00'))
        self.assertTrue(Bitacora.objects.filter(residencial=self.res1, modulo='RRHH').exists())
