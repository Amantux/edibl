"""The one eager-loading recipe for StockLot readers.

Everything `stock_out` (and the polled readers: /dashboard, /ha/sensors, /plan)
reads off a lot, loaded up front so N lots cost a constant handful of queries
instead of ~2N lazy loads. Lives in services/ so routers and services share it.
"""
from sqlalchemy.orm import selectinload

from ..models import OwnFood, Product, StockLot


def product_load_opts():
    """What `product_out` reads off a product that another table holds."""
    return (selectinload(Product.own_food).selectinload(OwnFood.measures),
            selectinload(Product.item_weights), selectinload(Product.barcodes),
            selectinload(Product.food_names))


def stock_load_opts():
    return (
        selectinload(StockLot.product).selectinload(Product.own_food)
        .selectinload(OwnFood.measures),
        selectinload(StockLot.product).selectinload(Product.item_weights),
        selectinload(StockLot.product).selectinload(Product.barcodes),
        selectinload(StockLot.product).selectinload(Product.food_names),
        selectinload(StockLot.location),
        selectinload(StockLot.created_by_user),
        selectinload(StockLot.acquisition_lot),
    )
