from sqlalchemy.orm import Session
from sqlalchemy import func, or_
from app.models.client import Client
from app.core.enums import ClientStatus
from app.core.exceptions import AppError


class ClientRepository:
    def __init__(self, db: Session):
        self.db = db

    def search(self, org_id, name=None, status=None, limit=10, offset=0):
        query = self.db.query(Client).filter(Client.org_id == org_id, Client.deleted_at.is_(None))
        if status is not None:
            query = query.filter(Client.status == status)
        if name is not None:
            for word in name.lower().split():
                query = query.filter(or_(
                    func.lower(Client.first_name).contains(word, autoescape=True),
                    func.lower(Client.last_name).contains(word, autoescape=True),
                ))
        total = query.count()
        return query.order_by(func.lower(Client.first_name), func.lower(Client.last_name), Client.id).offset(offset).limit(limit).all(), total

    def get_active_client(self, client_id, org_id) -> Client:
        """Fetch a non-deleted client by primary key scoped to an organisation.

        Returns the client; care-team projection is attached by the service.
        Raises AppError with 404 if no matching active record exists —
        never returns None.

        Args:
            client_id: Primary key of the client to fetch.
            org_id: Organisation the client must belong to (tenant isolation).

        Returns:
            The matching Client ORM instance with its stored profile fields.

        Raises:
            AppError: If no active client matches client_id and org_id.
        """
        client = (
            self.db.query(Client)
            .filter(
                Client.id == client_id,
                Client.org_id == org_id,
                Client.deleted_at == None,  # noqa: E711
            )
            .first()
        )
        if not client:
            raise AppError(status_code=404, code="NOT_FOUND", message="Client not found")
        return client

    def get_by_id(self, client_id) -> Client | None:
        """Fetch a client by primary key, with its stored profile fields.

        Used after insert or update to return the fully populated record.
        Does not filter on org_id or deleted_at — use only when the caller
        already holds a valid client instance from a prior scoped query.

        Args:
            client_id: Primary key of the client to fetch.

        Returns:
            The matching Client ORM instance with its stored profile fields,
            or None if no record exists.
        """
        return (
            self.db.query(Client)
            .filter(Client.id == client_id)
            .first()
        )

    def get_all(self, org_id, status: ClientStatus | None = None) -> list[Client]:
        """Fetch all non-deleted clients for an organisation.

        Optionally filters
        by client status. Results are unordered.

        Args:
            org_id: Organisation scope (tenant isolation).
            status: If provided, only clients with this status are returned.

        Returns:
            List of Client ORM instances with its stored profile fields.
            Returns an empty list if no clients exist.
        """
        query = (
            self.db.query(Client)
            .filter(
                Client.org_id == org_id,
                Client.deleted_at == None,  # noqa: E711
            )
        )
        if status is not None:
            query = query.filter(Client.status == status)
        return query.all()

    def add(self, client: Client) -> None:
        """Stage a new Client for insertion.

        Does not commit — the caller is responsible for calling db.commit().

        Args:
            client: The Client ORM instance to stage.
        """
        self.db.add(client)
