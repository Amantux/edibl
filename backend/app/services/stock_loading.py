"""The one eager-loading recipe for StockLot readers.

Everything `stock_out` (and the polled readers: /dashboard, /ha/sensors, /plan)
reads off a lot, loaded up front so N lots cost a constant handful of queries
instead of ~2N lazy loads. Lives in services/ so routers and services share it.
"""
from sqlalchemy.orm import selectinload

from ..models import StockLot


def stock_load_opts():
    return (
        selectinload(StockLot.product),
        selectinload(StockLot.location),
        selectinload(StockLot.created_by_user),
        selectinload(StockLot.acquisition_lot),
    )
