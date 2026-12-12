from datetime import datetime
from pydantic import BaseModel, ConfigDict, EmailStr, Field


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    account_type: str
    roles: list[str] = []


class StaffLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)


class CustomerRegisterRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    password: str = Field(min_length=6)


class CustomerLoginRequest(BaseModel):
    phone: str = Field(min_length=6, max_length=30)
    password: str = Field(min_length=6)


class RoleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    description: str | None = None


class UserCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = None
    password: str = Field(min_length=6)
    role_codes: list[str] = Field(min_length=1)


class UserUpdate(BaseModel):
    full_name: str | None = None
    phone: str | None = None
    is_active: bool | None = None
    role_codes: list[str] | None = None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    full_name: str
    email: EmailStr
    phone: str | None
    is_active: bool
    roles: list[RoleOut]
    created_at: datetime


class CustomerAddressCreate(BaseModel):
    label: str = "Domicile"
    street: str
    district: str | None = None
    city: str
    instructions: str | None = None
    is_default: bool = False


class CustomerAddressOut(CustomerAddressCreate):
    model_config = ConfigDict(from_attributes=True)
    id: int


class CustomerCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=6, max_length=30)
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None


class CustomerUpdate(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None
    notes: str | None = None
    is_active: bool | None = None


class CustomerSelfUpdate(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None
    preferences: str | None = None


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    first_name: str
    last_name: str
    phone: str
    email: EmailStr | None
    preferences: str | None
    notes: str | None
    is_active: bool
    addresses: list[CustomerAddressOut] = []
    created_at: datetime


class CustomerDetailOut(CustomerOut):
    orders_count: int = 0
    total_spent: float = 0.0
    last_order_at: datetime | None = None

