from threading import Lock

from supabase import create_client, Client
from app.core.config import settings

# Lazy Singleton: The client is created ONCE on the first call,
# then reused for every subsequent request. This avoids the cost of
# rebuilding HTTP connection pools, auth headers, and internal
# sub-clients (GoTrue, PostgREST, etc.) on every single request.
_client: Client | None = None
_client_lock = Lock()

def get_supabase_client() -> Client:
    global _client
    with _client_lock:
        if _client is None:
            _client = create_client(settings.supabase_url, settings.supabase_secret_key)
        return _client
