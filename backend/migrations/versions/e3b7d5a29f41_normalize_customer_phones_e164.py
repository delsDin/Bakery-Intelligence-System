"""Normalisation E.164 des téléphones clients et index unique lower(email).

Revision ID: e3b7d5a29f41
Revises: d2a9c4f18e73
Create Date: 2026-12-10 19:55:00.000000
"""

import os
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3b7d5a29f41"
down_revision: Union[str, Sequence[str], None] = "d2a9c4f18e73"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STRIP_RE = re.compile(r"[\s\-().\/]+")


def _to_e164(raw_phone: str, default_cc: str = "229") -> str:
    cleaned = _STRIP_RE.sub("", (raw_phone or "").strip())
    if not cleaned:
        return raw_phone
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        digits = re.sub(r"\D", "", cleaned[1:])
        return f"+{digits}" if digits else raw_phone
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return raw_phone
    if digits.startswith(default_cc) and len(digits) >= len(default_cc) + 6:
        return f"+{digits}"
    return f"+{default_cc}{digits}"


def upgrade() -> None:
    """Normalise les téléphones existants en E.164 et ajoute un index unique sur lower(email)."""
    conn = op.get_bind()
    default_cc = re.sub(r"\D", "", os.getenv("DEFAULT_COUNTRY_CODE", "229")) or "229"
    rows = conn.execute(sa.text("SELECT id, phone FROM customers ORDER BY id ASC")).fetchall()
    existing_phones = {row[1] for row in rows}
    for cust_id, raw_phone in rows:
        if not raw_phone:
            continue
        normalized = _to_e164(str(raw_phone), default_cc=default_cc)
        if normalized != raw_phone and normalized not in existing_phones:
            conn.execute(
                sa.text("UPDATE customers SET phone = :phone WHERE id = :id"),
                {"phone": normalized, "id": cust_id},
            )
            existing_phones.discard(raw_phone)
            existing_phones.add(normalized)

    # Normalise les e-mails existants en 2 passes pour éviter toute collision sur ix_customers_email
    email_rows = conn.execute(
        sa.text("SELECT id, email FROM customers WHERE email IS NOT NULL ORDER BY id ASC")
    ).fetchall()
    seen_emails: set[str] = set()
    duplicate_ids: list[int] = []
    to_lowercase: list[tuple[int, str]] = []
    for cust_id, raw_email in email_rows:
        norm_email = str(raw_email).strip().lower()
        if norm_email in seen_emails:
            duplicate_ids.append(int(cust_id))
        else:
            seen_emails.add(norm_email)
            if norm_email != raw_email:
                to_lowercase.append((int(cust_id), norm_email))

    for cust_id in duplicate_ids:
        conn.execute(sa.text("UPDATE customers SET email = NULL WHERE id = :id"), {"id": cust_id})
    for cust_id, norm_email in to_lowercase:
        conn.execute(
            sa.text("UPDATE customers SET email = :email WHERE id = :id"),
            {"email": norm_email, "id": cust_id},
        )

    op.create_index(
        "uq_customers_email_lower",
        "customers",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
        sqlite_where=sa.text("email IS NOT NULL"),
    )


def downgrade() -> None:
    """Supprime l'index unique insensible à la casse sur customers(lower(email))."""
    op.drop_index("uq_customers_email_lower", table_name="customers")

