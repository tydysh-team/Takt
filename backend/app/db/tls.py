import ssl

from app.core.config import Settings


def postgres_connect_args(settings: Settings) -> dict[str, ssl.SSLContext]:
    """Require a validated PostgreSQL server certificate when a service CA is configured."""
    if settings.database_tls_ca_file is None:
        return {}
    return {"ssl": ssl.create_default_context(cafile=settings.database_tls_ca_file)}
