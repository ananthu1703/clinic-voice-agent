from datetime import date

from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Appointment, Doctor, Patient, Slot
from app.seed import seed_demo_clinic


async def test_seed_builds_a_usable_demo_clinic(session: AsyncSession) -> None:
    await seed_demo_clinic(session, today=date(2026, 12, 11))

    async def count(model: type) -> int:
        return (await session.exec(select(func.count()).select_from(model))).one()

    assert await count(Doctor) == 3
    assert await count(Patient) == 10
    slots, booked = await count(Slot), await count(Appointment)
    # 14 working days x 3 doctors x 14 half-hour slots (9-17, no lunch hour).
    assert slots == 14 * 3 * 14
    assert booked == slots // 3
