"""Reglas puras del runner: sorteos y generadores, CERO dependencias.

Todo lo que aca vive es deterministico bajo seed y testeable sin
navegador: la ruleta de paises con pesos, la eleccion human-biased de
URLs y el fbclid sintetico (puerto del ejemplo, misma forma).

Porque las reglas de negocio NO viven pegadas al driver que las usa —
eso era el problema del ejemplo: GetRandomCountry adentro de
UserEmulator, imposible de testear sin lanzar Chrome.
"""

from __future__ import annotations

import random
import re
import string
import urllib.parse
from typing import Dict, List, Optional


# ----------------------------------------------------------------------
# ruletas
# ----------------------------------------------------------------------
def roll_weighted(weights: Dict[str, float], rng: random.Random) -> Optional[str]:
    """Sortea una clave por su peso relativo (no necesitan sumar 100).

    ``{"us": 70, "mx": 30}`` y ``{"us": 7, "mx": 3}`` son lo mismo.
    Devuelve ``None`` si el dict esta vacio.
    """
    if not weights:
        return None
    keys = list(weights.keys())
    vals = [max(0.0, float(weights[k])) for k in keys]
    if sum(vals) <= 0:
        return keys[0]
    return rng.choices(keys, weights=vals, k=1)[0]


class HumanUrlPicker:
    """Elige URL destino con sesgo humano — fiel al HumanBiasedSelector
    del FV3.0PLUS (verificado contra su codigo):

        weights[selected] += reinforcement      # ADITIVO, no multiplicativo

    El refuerzo aditivo genera el sesgo organico suave del original:
    la favorita crece linealmente, no exponencialmente. Un puerto
    anterior usaba *= (multiplicativo) y congelaba la favorita: corregido.
    ``epsilon`` (default 0 = igual que el original) agrega exploracion
    pura sin refuerzo si lo queres.
    """

    def __init__(self, urls: List[str], reinforcement: float = 1.2,
                 epsilon: float = 0.0, rng: Optional[random.Random] = None):
        if not urls:
            raise ValueError("sin URLs no hay nada que elegir")
        self.urls = list(urls)
        self.reinforcement = float(reinforcement)
        self.epsilon = float(epsilon)
        # todos arrancan con el mismo peso inicial, como el original
        self._scores = {u: 1.0 for u in self.urls}
        self._rng = rng or random.Random()

    def choose(self) -> str:
        if self.epsilon and self._rng.random() < self.epsilon:
            return self._rng.choice(self.urls)  # explorar sin reforzar
        picked = roll_weighted(self._scores, self._rng) or self.urls[0]
        # refuerzo acumulativo ADITIVO — la marca del original
        self._scores[picked] = self._scores.get(picked, 1.0) + self.reinforcement
        return picked


# ----------------------------------------------------------------------
# fbclid — token sintetico con la forma real de Meta (IwAR + ~62 chars)
# ----------------------------------------------------------------------
def generate_fbclid(rng: Optional[random.Random] = None) -> str:
    rng = rng or random
    chars = string.ascii_letters + string.digits + "_-"
    payload = "".join(rng.choices(chars, k=62))
    return "IwAR{0}".format(payload)


def inject_fbclid(url: str, rng: Optional[random.Random] = None) -> str:
    """Inserta/reemplaza el query param fbclid (puerto del ejemplo)."""
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    query["fbclid"] = [generate_fbclid(rng)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.urlunparse(parsed._replace(query=new_query))


# ----------------------------------------------------------------------
# referer por entorno (el ejemplo lo tenia hardcodeado 85/15)
# ----------------------------------------------------------------------
REFERRER_BY_ENV = {
    "facebook_app": "https://lm.facebook.com/",   # shim in-app de Android
    "chrome_facebook": "https://m.facebook.com/",  # click desde m.facebook
}


def referer_for(environment: str, mode: str, custom: str = "") -> Optional[str]:
    """Referer de ESTA sesion segun el entorno sorteado por el nucleo.

    mode:
      * ``auto``   -> lm.facebook (in-app) o m.facebook (browser movil)
      * ``custom`` -> lo que ponga el usuario (None si vacio)
      * ``none``   -> sin referer
    """
    if mode == "none":
        return None
    if mode == "custom":
        raw = (custom or "").strip()
        if not raw:
            return None
        if "://" not in raw:
            raw = "https://" + raw
        return raw
    return REFERRER_BY_ENV.get(environment)


# ----------------------------------------------------------------------
# validacion de URLs (puerto de es_enlace del ejemplo, sin la regex)
# ----------------------------------------------------------------------
def is_http_url(value: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(value.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def domains_of(urls: List[str]) -> List[str]:
    """Netloc de cada URL (para la ventana anti-IP-repetida)."""
    out = []
    for url in urls:
        try:
            host = urllib.parse.urlsplit(url.strip()).netloc
        except ValueError:
            host = ""
        if host:
            out.append(host)
    return out


__all__ = [
    "roll_weighted",
    "HumanUrlPicker",
    "generate_fbclid",
    "inject_fbclid",
    "referer_for",
    "is_http_url",
    "domains_of",
]
