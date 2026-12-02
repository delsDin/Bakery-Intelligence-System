from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.core.permissions import permission_registry
from app.core.security import hash_password
from app.models import AuditLog, Role, User
from app.modules.core_auth.permissions import CORE_USERS_MANAGE
from app.modules.core_auth.schemas import RoleOut, UserCreate, UserOut, UserUpdate

router = APIRouter(prefix="/api/users", tags=["Personnel et Rôles"])


@router.get("/roles", response_model=list[RoleOut])
def list_roles(
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_USERS_MANAGE)),
):
    return list(db.scalars(select(Role).order_by(Role.id)).all())


class PermissionSpecOut(BaseModel):
    """Spécification publique d'une permission déclarée par un module métier."""

    code: str
    module: str
    description: str
    default_roles: list[str]


@router.get("/permissions", response_model=list[PermissionSpecOut])
def list_declared_permissions(
    module: str | None = None,
    _: User = Depends(require_permission(CORE_USERS_MANAGE)),
):
    """Liste les permissions granulaires déclarées par chaque module métier."""
    if module:
        return permission_registry.list_for_module(module)
    return permission_registry.list_all()


@router.get("", response_model=list[UserOut])
def list_users(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(CORE_USERS_MANAGE)),
):
    return list(db.scalars(select(User).order_by(User.id).offset(skip).limit(limit)).all())


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_USERS_MANAGE)),
):
    if db.scalar(select(User).where(User.email == payload.email)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cet e-mail est déjà utilisé")

    roles = list(db.scalars(select(Role).where(Role.code.in_(payload.role_codes))).all())
    if len(roles) != len(set(payload.role_codes)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Un ou plusieurs rôles sont invalides")

    user = User(
        full_name=payload.full_name,
        email=payload.email,
        phone=payload.phone,
        password_hash=hash_password(payload.password),
        roles=roles,
    )
    db.add(user)
    db.flush()
    db.add(AuditLog(user_id=admin.id, action="create_user", entity_type="user", entity_id=str(user.id)))
    db.commit()
    db.refresh(user)
    return user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_permission(CORE_USERS_MANAGE)),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utilisateur introuvable")

    if payload.full_name is not None:
        user.full_name = payload.full_name
    if payload.phone is not None:
        user.phone = payload.phone
    if payload.is_active is not None:
        if user.id == admin.id and payload.is_active is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vous ne pouvez pas désactiver votre propre compte administrateur",
            )
        user.is_active = payload.is_active
    if payload.role_codes is not None:
        if user.id == admin.id and "admin" not in payload.role_codes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vous ne pouvez pas retirer le rôle administrateur de votre propre compte",
            )
        roles = list(db.scalars(select(Role).where(Role.code.in_(payload.role_codes))).all())
        if len(roles) != len(set(payload.role_codes)):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Rôles invalides")
        user.roles = roles

    db.add(AuditLog(user_id=admin.id, action="update_user", entity_type="user", entity_id=str(user.id)))
    db.commit()
    db.refresh(user)
    return user

