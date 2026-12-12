"""Configuracion GLOBAL del proyecto (tabla ``setting`` key-value).

Aca vive lo que NO depende de un perfil: los proxies que usa el
CHECKER para consultar ipscore.me (ipscore rate-limitea por IP — el
checker sale por SUS propios proxies, no por los del bot), el umbral
de caidas consecutivas del checker que para todo el flujo, el cap
global de hilos y defaults de nuevos perfiles.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from .db import db

DEFAULTS: Dict[str, str] = {
    # CSV de URLs completas de proxy para el checker:
    #   http://user:pass@gate.vendor.com:8000,http://user:pass@g2:8000
    # Vacia -> el checker sale directo (solo pruebas; warn en el log).
    "checker_proxies": "",
    # Caídas CONSECUTIVAS del checker que paran TODO el job
    # (fail-closed: con el check activo, sin score no hay vista).
    "checker_max_failures": "5",
    # Fallos CONSECUTIVOS del checker que ROTAN su proxy/sesion
    # (semantica StickyRotationProvider: mantiene el que funciona).
    "checker_rotate_after": "3",
    # Tamano objetivo del banco (sesiones): el llenado adaptativo
    # llena por DEFICIT contra este objetivo ponderado por pais.
    "pool_target_size": "30",
    # Cap global de workers por job (sanidad del host).
    "max_threads": "32",
    # Default de ip_endpoint para configs nuevas.
    "ip_endpoint": "https://api.ipify.org/?format=json",
    # ventanas por proveedor (minutos), CSV host:minutos — defaults
    # verificados de las docs: nodemaven sticky 24h, dataimpulse ~30min
    "provider_ttls": "gate.nodemaven.com:8080:1440, gw.dataimpulse.com:823:30",
    # Ultimo error del scheduler (lo escribe el, lo lee la UI).
    "scheduler_last_error": "",
}

_LIST_KEYS = {"checker_proxies"}
_INT_KEYS = {"checker_max_failures", "checker_rotate_after",
             "max_threads", "pool_target_size"}


def get_all() -> Dict[str, Any]:
    """Snapshot tipado: CSV->list para _LIST_KEYS, int para _INT_KEYS."""
    stored = dict(DEFAULTS)
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM setting").fetchall()
    for row in rows:
        stored[row["key"]] = row["value"]

    out: Dict[str, Any] = dict(stored)
    for key in _LIST_KEYS:
        if key in out:
            out[key] = [u.strip() for u in str(out[key]).split(",")
                        if u.strip()]
    for key in _INT_KEYS:
        if key in out:
            try:
                out[key] = int(str(out[key]))
            except ValueError:
                out[key] = int(DEFAULTS[key])
    return out


def set_many(values: Dict[str, Any]) -> None:
    """Upsert de las claves dadas (normaliza listas a CSV)."""
    with db() as conn:
        for key, value in values.items():
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v).strip() for v in value)
            conn.execute(
                "INSERT INTO setting (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)))


def raw_for_form() -> Dict[str, str]:
    """Valores crudos (texto) para pintar el form de settings."""
    stored = dict(DEFAULTS)
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM setting").fetchall()
    for row in rows:
        stored[row["key"]] = row["value"]
    return stored


__all__ = ["DEFAULTS", "get_all", "set_many", "raw_for_form"]
