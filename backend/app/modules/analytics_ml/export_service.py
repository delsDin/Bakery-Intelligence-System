"""Service d'extraction et de sérialisation de rapports en CSV et Excel.

Ce module prépare les jeux de données tabulaires pour les commandes, la
rentabilité par produit et les dépenses opérationnelles, puis les convertit en
flux binaires CSV (UTF-8 avec BOM) ou classeur Excel (.xlsx).
"""

import csv
from datetime import date, datetime, time, timezone
from decimal import Decimal
from io import BytesIO, StringIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Expense, Order, OrderChannel, OrderStatus


def serialize_to_csv(headers: list[str], rows: list[list[Any]]) -> bytes:
    """Sérialise un tableau de données en CSV UTF-8 avec BOM."""
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def serialize_to_xlsx(sheet_title: str, headers: list[str], rows: list[list[Any]]) -> bytes:
    """Sérialise un tableau de données en classeur Excel (.xlsx) avec en-têtes en gras."""
    wb = Workbook()
    ws = wb.active
    if ws is None:
        ws = wb.create_sheet(title=sheet_title[:31])
    else:
        ws.title = sheet_title[:31]
    ws.append(headers)

    bold_font = Font(bold=True)
    for cell in ws[1]:
        cell.font = bold_font

    for row in rows:
        ws.append(row)

    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def build_orders_dataset(
    db: Session,
    date_from: date | None = None,
    date_to: date | None = None,
    channel: OrderChannel | None = None,
    status_filter: OrderStatus | None = None,
) -> tuple[list[str], list[list[Any]]]:
    """Construit le tableau exportable des commandes filtrées."""
    stmt = select(Order)
    if date_from is not None:
        stmt = stmt.where(Order.created_at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc))
    if date_to is not None:
        stmt = stmt.where(Order.created_at <= datetime.combine(date_to, time.max, tzinfo=timezone.utc))
    if channel is not None:
        stmt = stmt.where(Order.channel == channel)
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter)

    orders = list(db.scalars(stmt.order_by(Order.created_at.desc())).all())
    headers = [
        "Reference",
        "Date",
        "Client",
        "Telephone",
        "Canal",
        "Statut",
        "Mode_reception",
        "Sous_total",
        "Reduction",
        "Frais_livraison",
        "Total",
        "Paye",
        "Solde_du",
    ]
    rows = [
        [
            o.reference,
            o.created_at.strftime("%Y-%m-%d %H:%M"),
            f"{o.customer.first_name} {o.customer.last_name}" if o.customer else "",
            o.customer.phone if o.customer else "",
            o.channel.value,
            o.status.value,
            o.reception_mode.value,
            float(o.subtotal_amount),
            float(o.discount_amount),
            float(o.delivery_fee),
            float(o.total_amount),
            float(o.paid_amount),
            float(o.balance_due),
        ]
        for o in orders
    ]
    return headers, rows


def build_profitability_dataset(
    db: Session,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[list[str], list[list[Any]]]:
    """Construit le tableau exportable de rentabilité estimée par produit."""
    valid_statuses = [
        s for s in OrderStatus if s not in (OrderStatus.CANCELLED, OrderStatus.REFUSED)
    ]
    stmt = select(Order).where(Order.status.in_(valid_statuses))
    if date_from is not None:
        stmt = stmt.where(Order.created_at >= datetime.combine(date_from, time.min, tzinfo=timezone.utc))
    if date_to is not None:
        stmt = stmt.where(Order.created_at <= datetime.combine(date_to, time.max, tzinfo=timezone.utc))

    orders = list(db.scalars(stmt).all())
    stats: dict[str, dict[str, Any]] = {}

    for order in orders:
        for item in order.items:
            entry = stats.setdefault(
                item.product_name,
                {"units": 0, "revenue": Decimal("0.00"), "cost": Decimal("0.00")},
            )
            entry["units"] += item.quantity
            entry["revenue"] += item.line_total
            entry["cost"] += item.unit_cost_snapshot * Decimal(item.quantity)

    headers = [
        "Produit",
        "Unites_vendues",
        "Chiffre_affaires",
        "Cout_fabrication",
        "Marge_brute_estimee",
        "Taux_marge_pct",
    ]
    rows: list[list[Any]] = []
    for name, data in sorted(stats.items(), key=lambda pair: pair[1]["revenue"] - pair[1]["cost"], reverse=True):
        revenue = data["revenue"]
        cost = data["cost"]
        margin = revenue - cost
        rate = (margin / revenue * Decimal("100")).quantize(Decimal("0.01")) if revenue > 0 else Decimal("0.00")
        rows.append([name, data["units"], float(revenue), float(cost), float(margin), float(rate)])
    return headers, rows


def build_expenses_dataset(
    db: Session,
    date_from: date | None = None,
    date_to: date | None = None,
    category: str | None = None,
) -> tuple[list[str], list[list[Any]]]:
    """Construit le tableau exportable des dépenses opérationnelles."""
    stmt = select(Expense)
    if date_from is not None:
        stmt = stmt.where(Expense.expense_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Expense.expense_date <= date_to)
    if category:
        stmt = stmt.where(Expense.category == category)

    expenses = list(db.scalars(stmt.order_by(Expense.expense_date.desc())).all())
    headers = ["Date", "Categorie", "Description", "Montant", "Notes"]
    rows = [
        [
            e.expense_date.isoformat(),
            e.category,
            e.description,
            float(e.amount),
            e.notes or "",
        ]
        for e in expenses
    ]
    return headers, rows

