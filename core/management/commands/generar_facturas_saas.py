from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.models import SuscripcionResidencial
from core.services import generar_factura_saas_para_suscripcion


class Command(BaseCommand):
    help = 'Genera las facturas mensuales SaaS (FacturaSaaS) para suscripciones ACTIVAS sin duplicar por período.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dias-vencimiento',
            type=int,
            default=15,
            help='Días de plazo para el vencimiento de la factura generada (default: 15).'
        )

    def handle(self, *args, **options):
        hoy = timezone.now().date()
        periodo = hoy.replace(day=1)
        dias_vencimiento = options['dias_vencimiento']
        fecha_vencimiento = hoy + timedelta(days=dias_vencimiento)

        self.stdout.write(f"=== Generación de Facturas SaaS | Período: {periodo.strftime('%Y-%m')} ===")

        suscripciones_activas = SuscripcionResidencial.objects.filter(
            estado='ACTIVA'
        ).select_related('residencial', 'plan').prefetch_related('servicios_adicionales')

        creadas = 0
        omitidas = 0
        errores = 0

        for sub in suscripciones_activas:
            try:
                factura, created = generar_factura_saas_para_suscripcion(
                    suscripcion=sub,
                    periodo=periodo,
                    fecha_vencimiento=fecha_vencimiento,
                    usuario_ejecutor=None
                )
                if created:
                    creadas += 1
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"  + {sub.residencial.nombre}: Factura #{factura.id} creada por ${factura.monto}"
                        )
                    )
                else:
                    omitidas += 1
                    self.stdout.write(
                        f"  = {sub.residencial.nombre}: Ya tiene factura para {periodo.strftime('%Y-%m')} (omitida)."
                    )
            except Exception as exc:
                errores += 1
                self.stdout.write(
                    self.style.ERROR(f"  ! {sub.residencial.nombre}: Error - {exc}")
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"=== Finalizado: {creadas} creadas, {omitidas} omitidas, {errores} errores ==="
            )
        )
