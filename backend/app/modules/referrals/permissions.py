"""Permissions granulaires déclarées par le module referrals."""

from app.core.permissions import PermissionSpec

REFERRALS_SUPERVISE = "referrals:supervise"

PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(REFERRALS_SUPERVISE, "referrals", "Superviser l'ensemble des parrainages et récompenses attribuées", frozenset({"admin", "commercial"})),
)
