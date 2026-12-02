from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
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

