from minio import Minio
from minio.error import S3Error
import os

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "localhost:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
MINIO_SECURE = os.getenv("MINIO_SECURE", "false").lower() == "true"
DEFAULT_BUCKET = os.getenv("MINIO_BUCKET", "cloudstore")

client = Minio(
    MINIO_ENDPOINT,
    access_key=MINIO_ACCESS_KEY,
    secret_key=MINIO_SECRET_KEY,
    secure=MINIO_SECURE
)

def ensure_bucket(bucket_name: str = DEFAULT_BUCKET):
    """Create bucket if it doesn't exist."""
    try:
        if not client.bucket_exists(bucket_name):
            client.make_bucket(bucket_name)
            print(f"[MinIO] Bucket '{bucket_name}' created.")
        else:
            print(f"[MinIO] Bucket '{bucket_name}' already exists.")
    except S3Error as e:
        print(f"[MinIO] Error ensuring bucket: {e}")
        raise

def get_client():
    return client

def get_default_bucket():
    return DEFAULT_BUCKET
