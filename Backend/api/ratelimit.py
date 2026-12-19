"""Limitation du nombre de requêtes (anti force brute)."""
from slowapi import Limiter
from slowapi.util import get_remote_address

from config import config

# Derrière un reverse proxy (Render, Railway, Nginx...), lancer uvicorn avec
# --proxy-headers --forwarded-allow-ips="<ip du proxy>" pour que l'IP réelle
# du client soit utilisée, sinon tous les clients partagent le même quota.
limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=config.RATE_LIMIT_STORAGE_URI,
    enabled=config.RATE_LIMIT_ENABLED,
    headers_enabled=False,
)
