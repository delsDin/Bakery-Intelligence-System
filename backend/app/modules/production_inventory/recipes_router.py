from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.core.modules import require_module
from app.models import Ingredient, Product, Recipe, RecipeItem, User
from app.modules.production_inventory.schemas import (
    IngredientCreate,
    IngredientOut,
    IngredientUpdate,
    RecipeCostOut,
    RecipeCreate,
    RecipeDetailOut,
    RecipeItemDetailOut,
)
from app.modules.production_inventory.service import compute_production_ingredient_needs
from app.modules.orders.service import compute_product_production_cost

router = APIRouter(prefix="/api/recipes", tags=["Recettes et Ingrédients"], dependencies=[Depends(require_module("production_inventory"))])


@router.get("/ingredients", response_model=list[IngredientOut])
def list_ingredients(
    skip: int = 0,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    return list(db.scalars(select(Ingredient).order_by(Ingredient.name).offset(skip).limit(limit)).all())


@router.post("/ingredients", response_model=IngredientOut, status_code=status.HTTP_201_CREATED)
def create_ingredient(
    payload: IngredientCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "stocks_finances")),
):
    if db.scalar(select(Ingredient).where(Ingredient.name == payload.name)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cet ingrédient existe déjà")
    ingredient = Ingredient(**payload.model_dump())
    db.add(ingredient)
    db.commit()
    db.refresh(ingredient)
    return ingredient


@router.patch("/ingredients/{ingredient_id}", response_model=IngredientOut)
def update_ingredient(
    ingredient_id: int,
    payload: IngredientUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "stocks_finances")),
):
    ingredient = db.get(Ingredient, ingredient_id)
    if ingredient is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ingrédient introuvable")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        existing_ingredient = db.scalar(
            select(Ingredient).where(Ingredient.name == data["name"], Ingredient.id != ingredient.id)
        )
        if existing_ingredient is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cet ingrédient existe déjà")
    for field, value in data.items():
        setattr(ingredient, field, value)
    db.commit()
    db.refresh(ingredient)
    return ingredient


@router.get("/production-needs")
def get_production_ingredient_needs(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    return compute_production_ingredient_needs(db)


@router.post("", response_model=RecipeCostOut, status_code=status.HTTP_201_CREATED)
def create_or_replace_recipe(
    payload: RecipeCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production")),
):
    product = db.get(Product, payload.product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Produit introuvable")

    existing = db.scalar(select(Recipe).where(Recipe.product_id == payload.product_id))
    if existing is not None:
        db.delete(existing)
        db.flush()

    recipe = Recipe(
        product_id=payload.product_id,
        instructions=payload.instructions,
        yield_quantity=payload.yield_quantity,
    )
    for item_in in payload.items:
        if db.get(Ingredient, item_in.ingredient_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Ingrédient {item_in.ingredient_id} introuvable",
            )
        recipe.items.append(RecipeItem(ingredient_id=item_in.ingredient_id, quantity=item_in.quantity))

    db.add(recipe)
    db.commit()
    db.refresh(product)

    ingredients_cost, packaging_cost, total_cost = compute_product_production_cost(product)
    return RecipeCostOut(
        recipe_id=recipe.id,
        product_id=product.id,
        ingredients_cost=ingredients_cost,
        packaging_cost=packaging_cost,
        total_production_cost=total_cost,
        selling_price=product.base_price,
        estimated_gross_margin=(product.base_price - total_cost).quantize(Decimal("0.01")),
    )


@router.get("/product/{product_id}", response_model=RecipeDetailOut)
def get_recipe_detail(
    product_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    product = db.get(Product, product_id)
    if product is None or product.recipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recette introuvable pour ce produit")
    recipe = product.recipe
    return RecipeDetailOut(
        id=recipe.id,
        product_id=product.id,
        product_name=product.name,
        instructions=recipe.instructions,
        yield_quantity=recipe.yield_quantity,
        items=[
            RecipeItemDetailOut(
                id=item.id,
                ingredient_id=item.ingredient_id,
                ingredient_name=item.ingredient.name,
                unit=item.ingredient.unit,
                quantity=item.quantity,
                unit_cost=item.ingredient.unit_cost,
            )
            for item in recipe.items
        ],
    )


@router.get("/product/{product_id}/cost", response_model=RecipeCostOut)
def get_recipe_cost(
    product_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "production", "stocks_finances")),
):
    product = db.get(Product, product_id)
    if product is None or product.recipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recette introuvable pour ce produit")
    ingredients_cost, packaging_cost, total_cost = compute_product_production_cost(product)
    return RecipeCostOut(
        recipe_id=product.recipe.id,
        product_id=product.id,
        ingredients_cost=ingredients_cost,
        packaging_cost=packaging_cost,
        total_production_cost=total_cost,
        selling_price=product.base_price,
        estimated_gross_margin=(product.base_price - total_cost).quantize(Decimal("0.01")),
    )
