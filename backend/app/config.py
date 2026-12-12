from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg://classroom:classroom@localhost:5433/classroom"
    environment: str = "development"
    allowed_origins: str = "http://localhost:8080,http://127.0.0.1:8080,http://localhost:5173,http://127.0.0.1:5173"
    cookie_secure: bool = False
    session_hours: int = 12
    runner_mode: str = "disabled"
    runner_verified: bool = False
    sandbox_url: str = ""
    sandbox_token: str = ""
    judge0_url: str = ""
    judge0_token: str = ""
    judge0_language_id: int = 89
    runner_image_digest: str = ""
    runner_toolchain: str = "java17"
    worker_concurrency: int = 4
    queue_limit: int = 100
    queue_timeout_seconds: int = 120
    task_timeout_seconds: int = 300
    lease_seconds: int = 30
    cpu_time_limit: float = 2
    wall_time_limit: float = 5
    compile_time_limit: int = 15
    memory_limit: int = 524288
    max_processes_and_or_threads: int = 64
    output_limit_bytes: int = 65536
    max_file_size: int = 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
