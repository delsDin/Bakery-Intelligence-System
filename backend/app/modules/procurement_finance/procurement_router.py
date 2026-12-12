"""Routeur REST de gestion des fournisseurs et des achats d'approvisionnement.

Expose le CRUD des fournisseurs (/api/suppliers) et l'enregistrement des achats
(/api/purchases) liés automatiquement aux stocks, au CUMP et aux dépenses.
"""

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.modules.procurement_finance.permissions import PURCHASES_MANAGE, SUPPLIERS_MANAGE
from app.core.database import get_db
from app.core.modules import require_module
from app.models import Purchase, Supplier, User
from app.modules.procurement_finance import service as procurement_service

router = APIRouter(tags=["Fournisseurs et Achats"], dependencies=[Depends(require_module("procurement_finance"))])


class SupplierCreate(BaseModel):
    """Données de création d'un fournisseur."""

    name: str = Field(min_length=2, max_length=160)
    contact_name: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    address: str | None = None
    notes: str | None = None


class SupplierUpdate(BaseModel):
    """Données de mise à jour partielle d'un fournisseur."""

    name: str | None = None
    contact_name: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    address: str | None = None
    notes: str | None = None
    is_active: bool | None = None


class SupplierOut(BaseModel):
    """Représentation d'un fournisseur enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    contact_name: str | None
    phone: str | None
    email: EmailStr | None
    address: str | None
    notes: str | None
    is_active: bool


class PurchaseItemInput(BaseModel):
    """Ligne d'ingrédient dans une saisie d'achat."""

    ingredient_id: int
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)


class PurchaseCreate(BaseModel):
    """Données d'enregistrement d'un achat fournisseur."""

    supplier_id: int
    purchase_date: date
    notes: str | None = None
    items: list[PurchaseItemInput] = Field(min_length=1)


class PurchaseItemOut(BaseModel):
    """Représentation d'une ligne d'achat."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    ingredient_id: int
    quantity: Decimal
    unit_cost: Decimal
    line_total: Decimal


class PurchaseOut(BaseModel):
    """Représentation d'un achat enregistré."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    reference: str
    supplier_id: int
    expense_id: int | None
    purchase_date: date
    total_amount: Decimal
    notes: str | None
    items: list[PurchaseItemOut]
    created_at: datetime


@router.get("/api/suppliers", response_model=list[SupplierOut])
def list_suppliers(
    active_only: bool = True,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(SUPPLIERS_MANAGE)),
):
    """Liste les fournisseurs enregistrés."""
    stmt = select(Supplier)
    if active_only:
        stmt = stmt.where(Supplier.is_active.is_(True))
    return list(db.scalars(stmt.order_by(Supplier.name).offset(skip).limit(limit)).all())


@router.post("/api/suppliers", response_model=SupplierOut, status_code=status.HTTP_201_CREATED)
def create_supplier(
    payload: SupplierCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(SUPPLIERS_MANAGE)),
):
    """Crée une nouvelle fiche fournisseur."""
    if db.scalar(select(Supplier).where(Supplier.name == payload.name)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce fournisseur existe déjà")
    supplier = Supplier(**payload.model_dump())
    db.add(supplier)
    db.commit()
    db.refresh(supplier)
    return supplier


@router.patch("/api/suppliers/{supplier_id}", response_model=SupplierOut)
def update_supplier(
    supplier_id: int,
    payload: SupplierUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(SUPPLIERS_MANAGE)),
):
    """Met à jour les informations d'un fournisseur."""
    supplier = db.get(Supplier, supplier_id)
    if supplier is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fournisseur introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        existing_supplier = db.scalar(
            select(Supplier).where(Supplier.name == data["name"], Supplier.id != supplier.id)
        )
        if existing_supplier is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ce fournisseur existe déjà")
    for field, value in data.items():
        setattr(supplier, field, value)
    db.commit()
    db.refresh(supplier)
    return supplier


@router.get("/api/purchases", response_model=list[PurchaseOut])
def list_purchases(
    supplier_id: int | None = None,
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_permission(PURCHASES_MANAGE)),
):
    """Liste l'historique des achats fournisseurs."""
    stmt = select(Purchase)
    if supplier_id is not None:
        stmt = stmt.where(Purchase.supplier_id == supplier_id)
    return list(db.scalars(stmt.order_by(Purchase.purchase_date.desc()).offset(skip).limit(limit)).all())


@router.post("/api/purchases", response_model=PurchaseOut, status_code=status.HTTP_201_CREATED)
def create_purchase(
    payload: PurchaseCreate,
    db: Session = Depends(get_db),
    staff: User = Depends(require_permission(PURCHASES_MANAGE)),
):
    """Enregistre un achat fournisseur avec mise à jour automatique des stocks, CUMP et dépenses."""
    return procurement_service.record_purchase(
        db=db,
        supplier_id=payload.supplier_id,
        purchase_date=payload.purchase_date,
        items_data=[item.model_dump() for item in payload.items],
        notes=payload.notes,
        staff_user_id=staff.id,
    )

