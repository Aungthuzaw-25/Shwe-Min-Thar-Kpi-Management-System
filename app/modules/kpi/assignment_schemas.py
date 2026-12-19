from uuid import UUID

from pydantic import BaseModel


class KPIAssignmentCreate(BaseModel):
    department_id: UUID
    position_id: UUID
    user_id: UUID
    kpi_formula_id: UUID
    kpi_period_id: UUID
    # Replace flow: when the user already has an active assignment
    # for the period (different formula), replace=True soft-deletes
    # the old one and assigns the new formula in one transaction.
    replace: bool = False

class KPIBulkAssignmentCreate(BaseModel):
    department_id: UUID
    position_id: UUID
    user_ids: list[UUID]
    kpi_formula_id: UUID
    kpi_period_id: UUID