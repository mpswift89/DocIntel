"""Numbering under concurrency: every thread has its own database connection."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from crm_api.db import Base, SequenceRow, make_engine, make_sessionmaker, next_sequence


@pytest.mark.parametrize("name", ["hawb-2027", "invoice"])
def test_first_numbers_of_a_series_are_unique_under_concurrency(crm_db_url, name):
    engine = make_engine(crm_db_url)
    Base.metadata.create_all(engine, tables=[SequenceRow.__table__])
    Session = make_sessionmaker(engine)

    def take(_):
        with Session() as db:
            n = next_sequence(db, "t", name, start=100)
            db.commit()
            return n

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(take, range(40))) == list(range(101, 141))
    engine.dispose()
