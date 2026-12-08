"""Comandos de mantenimiento de `notifications` (SPEC-06 Fase C, §6.4).

Uso::

    python -m app.modules.notifications.cli enviar-correos [--lote 50]
    python -m app.modules.notifications.cli avisar-vencimientos

Son idempotentes y los programa el despliegue (``deploy/crontab``, D-N16). Terminan con
código 0 si todo anduvo, aunque no haya nada que hacer, y con código 2 si falta una
función pública de otro módulo (§6.4.5): así el latido de monitoreo no llega y avisa.
"""

import argparse
import asyncio
import sys

from app.database import AsyncSessionLocal
from app.modules.notifications.correo import LOTE, enviar_correos_pendientes
from app.modules.notifications.dependencias import DependenciaPendiente
from app.modules.notifications.vencimientos import avisar_vencimientos


async def _enviar_correos(args: argparse.Namespace) -> int:
    async with AsyncSessionLocal() as db:
        r = await enviar_correos_pendientes(db, lote=args.lote)
    print(
        f"Correos: {r.enviados} enviados, {r.reintentar} para reintentar, "
        f"{r.fallidos} fallidos, {r.omitidos} omitidos"
        + (". Se llegó al límite diario: el resto queda para la próxima corrida." if r.corte_por_limite else ".")
    )
    return 0


async def _avisar_vencimientos(args: argparse.Namespace) -> int:
    async with AsyncSessionLocal() as db:
        r = await avisar_vencimientos(db)
    print(
        f"Avisos de préstamos: {r.por_vencer} por vencer y {r.demorados} demorados nuevos; "
        f"{r.repetidos} ya avisados antes."
    )
    return 0


COMANDOS = {"enviar-correos": _enviar_correos, "avisar-vencimientos": _avisar_vencimientos}


async def _main(args: argparse.Namespace) -> int:
    try:
        return await COMANDOS[args.comando](args)
    except DependenciaPendiente as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _positivo(valor: str) -> int:
    numero = int(valor)
    if numero < 1:
        raise argparse.ArgumentTypeError("tiene que ser un entero positivo.")
    return numero


def construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.modules.notifications.cli")
    sub = parser.add_subparsers(dest="comando", required=True)
    enviar = sub.add_parser(
        "enviar-correos", help="Envía los correos pendientes de las notificaciones (RN-N17)."
    )
    enviar.add_argument("--lote", type=_positivo, default=LOTE)
    sub.add_parser(
        "avisar-vencimientos",
        help="Avisa los préstamos por vencer y demorados (NOV-03, RN-N20).",
    )
    return parser


def main() -> None:
    args = construir_parser().parse_args()
    sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
