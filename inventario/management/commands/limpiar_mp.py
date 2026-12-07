"""Limpieza de Materia Prima vieja.

Borra los rollos que entraron ANTES de una fecha (por defecto el 1 de agosto
de 2026) o que no tienen fecha de entrada capturada, PERO solo si no tienen
ningún historial: ni órdenes de producción, ni movimientos (salidas,
consumos, ajustes...), ni registros de calidad, ni nada más ligado. Los que
sí tienen historial se dejan intactos para no perder información.

Por seguridad, si no se pone --confirmar SOLO muestra qué borraría:

    python manage.py limpiar_mp                  # vista previa, no borra nada
    python manage.py limpiar_mp --confirmar      # borra

    python manage.py limpiar_mp --antes 2026-08-01 --confirmar   # otra fecha

Cada rollo borrado queda anotado en el Historial (Administración → Historial)
con sus datos principales.
"""
import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from inventario.models import MateriaPrima


def _relaciones_de_mp():
    """Todas las tablas que apuntan a MateriaPrima (órdenes, movimientos,
    calidad, etc.), descubiertas solas: si mañana se agrega otra tabla ligada
    a la MP, esta limpieza la respeta sin tener que tocar este archivo."""
    return [
        rel for rel in MateriaPrima._meta.related_objects
        if rel.one_to_many or rel.one_to_one or rel.many_to_many
    ]


def _historial_de(mp, relaciones):
    """Lista de lo que tiene ligado este rollo, p. ej. ['2 orden produccion',
    '1 movimiento mp']. Vacía = sin historial."""
    encontrados = []
    for rel in relaciones:
        modelo = rel.related_model
        if rel.many_to_many:
            n = getattr(mp, rel.get_accessor_name()).count()
        else:
            n = modelo._default_manager.filter(**{rel.field.name: mp}).count()
        if n:
            encontrados.append(f'{n} {modelo._meta.verbose_name}')
    return encontrados


class Command(BaseCommand):
    help = ('Borra los rollos de MP que entraron antes de una fecha (o sin fecha) y que no '
            'tienen historial. Sin --confirmar solo muestra la vista previa.')

    def add_arguments(self, parser):
        parser.add_argument('--antes', default='2026-08-01',
                            help='Se borran los que entraron ANTES de esta fecha (AAAA-MM-DD). Default: 2026-08-01.')
        parser.add_argument('--confirmar', action='store_true',
                            help='Borra de verdad. Sin esto solo se muestra qué se borraría.')

    def handle(self, *args, **opts):
        try:
            fecha_limite = datetime.date.fromisoformat(opts['antes'])
        except ValueError:
            raise CommandError('La fecha de --antes debe ir como AAAA-MM-DD, por ejemplo 2026-08-01.')

        candidatos = (
            MateriaPrima.objects
            .filter(Q(fecha_entrada__lt=fecha_limite) | Q(fecha_entrada__isnull=True))
            .select_related('cliente')
            .order_by('fecha_entrada', 'numero_mp')
        )
        relaciones = _relaciones_de_mp()

        borrar, conservar = [], []
        for mp in candidatos:
            historial = _historial_de(mp, relaciones)
            (conservar if historial else borrar).append((mp, historial))

        total = MateriaPrima.objects.count()
        self.stdout.write('')
        self.stdout.write(f'Rollos en el sistema: {total}')
        self.stdout.write(f'Entraron antes del {fecha_limite:%d/%m/%Y} o sin fecha: {len(borrar) + len(conservar)}')
        self.stdout.write(self.style.WARNING(f'  -> Se BORRAN (sin historial): {len(borrar)}'))
        self.stdout.write(f'  -> Se CONSERVAN (tienen historial): {len(conservar)}')
        self.stdout.write(f'Quedan después de la limpieza: {total - len(borrar)}')
        self.stdout.write('')

        if borrar:
            self.stdout.write('ROLLOS QUE SE BORRAN:')
            for mp, _ in borrar:
                self.stdout.write(f'  {mp.numero_mp:<22} entrada {self._fecha(mp):<10}  '
                                  f'peso {mp.peso if mp.peso is not None else "sin peso"}  '
                                  f'{mp.cliente or ""}')
            self.stdout.write('')
        if conservar:
            self.stdout.write('ROLLOS VIEJOS QUE SE CONSERVAN (por su historial):')
            for mp, historial in conservar:
                self.stdout.write(f'  {mp.numero_mp:<22} entrada {self._fecha(mp):<10}  ({", ".join(historial)})')
            self.stdout.write('')

        if not opts['confirmar']:
            self.stdout.write(self.style.NOTICE(
                'VISTA PREVIA: no se borró nada. Si la lista está bien, vuelve a correr con --confirmar.'))
            return
        if not borrar:
            self.stdout.write('No hay nada que borrar.')
            return

        from dashboard.models import HistorialCambio
        borrados = 0
        with transaction.atomic():
            for mp, _ in borrar:
                # Se revisa otra vez dentro de la transacción por si alguien le
                # registró algo al rollo entre la vista previa y este momento.
                if _historial_de(mp, relaciones):
                    continue
                HistorialCambio.objects.create(
                    tipo_objeto='MateriaPrima', objeto_id=mp.pk, objeto_str=mp.numero_mp,
                    accion='ELIMINAR', usuario=None,
                    descripcion=(f'Limpieza de MP antigua (entrada antes del {fecha_limite:%d/%m/%Y} o sin fecha, '
                                 f'sin historial). Rollo {mp.numero_mp}, cliente {mp.cliente or "—"}, '
                                 f'material {mp.material or "—"}, peso {self._kg(mp.peso)}, '
                                 f'peso restante {self._kg(mp.peso_restante)}, '
                                 f'entrada {self._fecha(mp)}, estado {mp.estado or "—"}.'),
                )
                mp.delete()
                borrados += 1
        self.stdout.write(self.style.SUCCESS(f'Listo: se borraron {borrados} rollos. Quedan {MateriaPrima.objects.count()}.'))

    @staticmethod
    def _kg(valor):
        return f'{valor} kg' if valor is not None else 'sin peso'

    @staticmethod
    def _fecha(mp):
        return mp.fecha_entrada.strftime('%d/%m/%Y') if mp.fecha_entrada else 'sin fecha'
