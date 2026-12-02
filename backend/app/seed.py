"""Initialisation idempotente des rôles métier et du compte administrateur.

Ce module peut être importé par le cycle de vie de l'application ou exécuté
directement en ligne de commande (python -m app.seed) lors du déploiement
en production après l'application des migrations Alembic.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import hash_password
from app.models import Role, User

DEFAULT_ROLES = [
    ("admin", "Administrateur", "Accès complet : utilisateurs, produits, recettes, promotions, paramètres et statistiques"),
    ("commercial", "Responsable commercial / vendeur", "Clients, commandes multicanales, paiements et catalogue"),
    ("production", "Responsable de production", "Commandes à fabriquer, préparation, recettes et besoins en ingrédients"),
    ("stocks_finances", "Responsable stocks et finances", "Stocks, dépenses, encaissements et marges"),
    ("livreur", "Livreur", "Portail livreur : tournées assignées, position GPS et confirmation de livraison"),
]


def seed_roles_and_admin(db: Session) -> None:
    """Crée les rôles par défaut et le compte administrateur s'ils n'existent pas."""
    roles_by_code: dict[str, Role] = {}
    for code, name, description in DEFAULT_ROLES:
        role = db.scalar(select(Role).where(Role.code == code))
        if role is None:
            role = Role(code=code, name=name, description=description)
            db.add(role)
            db.flush()
        roles_by_code[code] = role

    admin = db.scalar(select(User).where(User.email == settings.DEFAULT_ADMIN_EMAIL))
    if admin is None:
        admin = User(
            full_name=settings.DEFAULT_ADMIN_NAME,
            email=settings.DEFAULT_ADMIN_EMAIL,
            password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD),
            is_active=True,
            roles=[roles_by_code["admin"]],
        )
        db.add(admin)

    db.commit()


def run_seed() -> None:
    """Ouvre une session base de données et exécute l'initialisation idempotente."""
    with SessionLocal() as db:
        seed_roles_and_admin(db)


if __name__ == "__main__":
    run_seed()


