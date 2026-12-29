import hashlib

from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle

from .validators import normaliser_telephone


class PeriodeEnMinutesMixin:
    """Accepte une période exprimée en minutes, par exemple ``3/10min``."""

    def parse_rate(self, rate):
        if rate is None:
            return (None, None)
        nombre, periode = rate.split("/")
        if periode.endswith("min"):
            return int(nombre), int(periode[:-3]) * 60
        if periode.endswith("m"):
            return int(nombre), int(periode[:-1]) * 60
        return super().parse_rate(rate)


class RenvoiCodeThrottle(PeriodeEnMinutesMixin, ScopedRateThrottle):
    """Limite les renvois de code."""


class ConnexionTelephoneThrottle(PeriodeEnMinutesMixin, SimpleRateThrottle):
    """Limite les connexions par numéro visé, quelle que soit l'adresse IP.

    L'adresse IP vient d'un en-tête que l'appelant peut falsifier ; le numéro
    de téléphone ciblé, lui, ne peut pas être contourné.
    """

    scope = "login_telephone"

    def get_cache_key(self, request, view):
        donnees = request.data
        telephone = donnees.get("telephone") if hasattr(donnees, "get") else None
        if not telephone:
            return None
        empreinte = hashlib.sha256(
            normaliser_telephone(telephone).encode("utf-8")
        ).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": empreinte}
