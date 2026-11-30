from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.core.enums import EmploymentStatus, OrgMemberRole
from app.models.employment import Employment
from app.models.person import Person
from app.repositories.employment_repository import EmploymentRepository


@pytest.fixture
def member_search():
    # Execute real queries against disposable tables, without agency data or services.
    engine = create_engine("sqlite://")
    Person.__table__.create(engine)
    Employment.__table__.create(engine)
    with Session(engine) as db:
        org_id = uuid4()

        def add(first_name="Angela", last_name="Brown", *, person=None, **changes):
            if person is None:
                person = Person(
                    first_name=first_name, last_name=last_name,
                    email=f"{uuid4()}@example.test",
                )
                db.add(person)
                db.flush()
            employment = Employment(**({
                "person_id": person.id,
                "org_id": org_id,
                "role": OrgMemberRole.home_support_worker,
                "employment_status": EmploymentStatus.active,
            } | changes))
            db.add(employment)
            db.flush()
            return employment

        yield db, EmploymentRepository(db), org_id, add
    engine.dispose()


@pytest.mark.parametrize("name, expected_names", [
    ("Angela", {("Angela", "Brown"), ("Angela", "Smith")}),
    ("ANG", {("Angela", "Brown"), ("Angela", "Smith")}),
    ("brown", {("Angela", "Brown"), ("James", "Brown")}),
    ("  anGELA   bro  ", {("Angela", "Brown")}),
    ("brown angela", {("Angela", "Brown")}),
])
def test_search_matches_case_insensitive_name_parts_and_all_words(
    member_search, name, expected_names,
):
    _, repo, org_id, add = member_search
    add()
    add("Angela", "Smith")
    add("James", "Brown")

    matches, truncated = repo.search_by_name(org_id, name)

    assert {
        (row.person.first_name, row.person.last_name) for row in matches
    } == expected_names
    assert truncated is False


def test_search_scopes_membership_even_when_person_is_shared_between_agencies(member_search):
    db, repo, org_id, add = member_search
    worker = add()
    on_leave = add(employment_status=EmploymentStatus.on_leave)
    add(person=worker.person, org_id=uuid4())
    add(role=OrgMemberRole.owner)
    add(deleted_at=datetime.now(timezone.utc))
    expected_ids = {worker.id, on_leave.id}
    db.expunge_all()

    matches, truncated = repo.search_by_name(
        org_id, "Angela", role=OrgMemberRole.home_support_worker,
    )

    assert {row.id for row in matches} == expected_ids
    assert {row.org_id for row in matches} == {org_id}
    assert {row.employment_status for row in matches} == {
        EmploymentStatus.active, EmploymentStatus.on_leave,
    }
    # The joined person is already available, rather than lazily fetched per row.
    assert all("person" not in inspect(row).unloaded for row in matches)
    assert all(row.id != row.person.id for row in matches)
    assert truncated is False


def test_role_is_optional_for_reuse_by_other_member_lookups(member_search):
    _, repo, org_id, add = member_search
    worker = add()
    owner = add(role=OrgMemberRole.owner)
    matches, _ = repo.search_by_name(org_id, "Angela")
    assert {row.id for row in matches} == {worker.id, owner.id}
    matches, _ = repo.search_by_name(org_id, "Angela", role=OrgMemberRole.owner)
    assert [row.id for row in matches] == [owner.id]


@pytest.mark.parametrize("literal", ["%", "_", "/", "O'Neil"])
def test_search_treats_special_characters_as_literal_text(member_search, literal):
    _, repo, org_id, add = member_search
    expected = add(last_name=f"Test{literal}Name")
    add(last_name="TestOtherName")
    matches, truncated = repo.search_by_name(org_id, literal)
    assert [row.id for row in matches] == [expected.id]
    assert truncated is False


@pytest.mark.parametrize("name", ["Nobody", "Angela Missing"])
def test_no_match_returns_empty_results(member_search, name):
    _, repo, org_id, add = member_search
    add()
    assert repo.search_by_name(org_id, name) == ([], False)


def test_order_is_case_insensitive_with_id_tiebreaker_and_accurate_truncation(member_search):
    _, repo, org_id, add = member_search
    # Insert out of order, including identical names with explicit ID tie-breakers.
    # A hexadecimal letter prevents SQLite's UUID column from coercing these
    # deterministic test IDs to numbers (PostgreSQL has a native UUID type).
    third = add("Angela", "Brown", id=UUID("aaaaaaaa-0000-0000-0000-000000000003"))
    fourth = add("angela", "Zulu", id=UUID("aaaaaaaa-0000-0000-0000-000000000004"))
    second = add("ANGELA", "brown", id=UUID("aaaaaaaa-0000-0000-0000-000000000002"))
    first = add("Angela", "Adams", id=UUID("aaaaaaaa-0000-0000-0000-000000000001"))
    fifth = add("Zoe", "Angela", id=UUID("aaaaaaaa-0000-0000-0000-000000000005"))

    matches, truncated = repo.search_by_name(org_id, "Angela", limit=3)
    assert [row.id for row in matches] == [first.id, second.id, third.id]
    assert truncated is True

    matches, truncated = repo.search_by_name(org_id, "Angela", limit=5)
    assert [row.id for row in matches] == [
        first.id, second.id, third.id, fourth.id, fifth.id,
    ]
    assert truncated is False


def test_default_limit_is_ten_and_hidden_members_do_not_cause_truncation(member_search):
    _, repo, org_id, add = member_search
    for _ in range(10):
        add()
    add(org_id=uuid4())
    add(deleted_at=datetime.now(timezone.utc))
    add(role=OrgMemberRole.owner)

    matches, truncated = repo.search_by_name(
        org_id, "Angela", role=OrgMemberRole.home_support_worker,
    )
    assert len(matches) == 10
    assert truncated is False

    add()
    matches, truncated = repo.search_by_name(
        org_id, "Angela", role=OrgMemberRole.home_support_worker,
    )
    assert len(matches) == 10
    assert truncated is True


@pytest.mark.parametrize("name", ["", " \t\n ", "a" * 201])
def test_invalid_names_are_rejected_before_querying(member_search, name):
    _, repo, org_id, _ = member_search
    with pytest.raises(ValueError, match="Name must contain"):
        repo.search_by_name(org_id, name)


def test_missing_organization_is_rejected(member_search):
    _, repo, _, _ = member_search
    with pytest.raises(ValueError, match="organization is required"):
        repo.search_by_name(None, "Angela")


@pytest.mark.parametrize("limit", [0, -1])
def test_nonpositive_limits_are_rejected(member_search, limit):
    _, repo, org_id, _ = member_search
    with pytest.raises(ValueError, match="limit must be positive"):
        repo.search_by_name(org_id, "Angela", limit=limit)
