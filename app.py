from flask import Flask, request, jsonify, render_template, send_file, session, redirect, url_for
from minio.error import S3Error
from minio.commonconfig import CopySource
from datetime import timedelta
import minio_client as mc
import io
import os
import hashlib
import json
from functools import wraps

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET", "supersecretkey123")

# ─── User Store (JSON based) ────────────────────────────────────────────────
USER_DATA_FILE = "users.json"

def load_users():
    default_admin = {"admin": hashlib.sha256("admin123".encode()).hexdigest()}
    if not os.path.exists(USER_DATA_FILE):
        return default_admin
    try:
        with open(USER_DATA_FILE, "r") as f:
            u = json.load(f)
            if "admin" not in u: # Ensure admin always exists
                u["admin"] = default_admin["admin"]
            return u
    except:
        return default_admin

def save_user(username, password_hash):
    users = load_users()
    users[username] = password_hash
    with open(USER_DATA_FILE, "w") as f:
        json.dump(users, f, indent=4)

USERS = load_users()

MAX_FILE_SIZE_MB = 2048
app.config['MAX_CONTENT_LENGTH'] = 2048 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
BUCKET_MAP = {
    "images": "cloudstore-images",
    "docs":   "cloudstore-docs",
    "videos": "cloudstore-videos",
    "other":  "cloudstore-other",
}

# ─── Helpers ─────────────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated

def get_bucket_for_type(content_type: str) -> str:
    if content_type in ALLOWED_IMAGE_TYPES:
        return BUCKET_MAP["images"]
    if content_type.startswith("video/"):
        return BUCKET_MAP["videos"]
    if content_type in {"application/pdf", "application/msword",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        "text/plain"}:
        return BUCKET_MAP["docs"]
    return BUCKET_MAP["other"]

def ensure_all_buckets():
    for bucket in BUCKET_MAP.values():
        mc.ensure_bucket(bucket)

# ─── Auth Routes ─────────────────────────────────────────────────────────────

@app.route("/api/login", methods=["POST"])
def login():
    global USERS
    USERS = load_users()
    data = request.get_json()
    username = data.get("username", "").strip().lower()
    password = data.get("password", "")
    hashed = hashlib.sha256(password.encode()).hexdigest()
    if username in USERS and USERS[username] == hashed:
        session["user"] = username
        return jsonify({"message": f"Welcome, {username}!", "user": username})
    return jsonify({"error": "Invalid credentials"}), 401

@app.route("/api/signup", methods=["POST"])
def signup():
    global USERS
    data = request.get_json()
    username = data.get("username", "").strip().lower()
    password = data.get("password", "")
    
    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    
    USERS = load_users()
    if username in USERS:
        return jsonify({"error": "User already exists"}), 400
    
    hashed = hashlib.sha256(password.encode()).hexdigest()
    save_user(username, hashed)
    USERS = load_users()
    
    session["user"] = username
    return jsonify({"message": "Account created successfully", "user": username})

@app.route("/api/logout", methods=["POST"])
def logout():
    session.pop("user", None)
    return jsonify({"message": "Logged out"})

@app.route("/api/me")
def me():
    if "user" in session:
        return jsonify({"user": session["user"]})
    return jsonify({"user": None})

# ─── File Routes ─────────────────────────────────────────────────────────────

@app.route("/api/upload", methods=["POST"])
@login_required
def upload():
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    folder = request.form.get("folder", "").strip().strip("/")
    user = session["user"]

    if file.filename == "":
        return jsonify({"error": "Empty filename"}), 400

    # Size check
    file.seek(0, 2)
    size = file.tell()
    file.seek(0)
    if size > MAX_FILE_SIZE_MB * 1024 * 1024:
        return jsonify({"error": f"File exceeds {MAX_FILE_SIZE_MB}MB limit"}), 413

    content_type = file.content_type or "application/octet-stream"
    bucket = get_bucket_for_type(content_type)

    # Isolation: always prefix with username/
    full_folder = f"{user}/{folder}".strip("/")
    object_name = f"{full_folder}/{file.filename}" if full_folder else file.filename

    try:
        client = mc.get_client()
        client.put_object(
            bucket,
            object_name,
            file.stream,
            length=size,
            content_type=content_type,
        )
        return jsonify({
            "message": "Upload successful",
            "file": object_name,
            "bucket": bucket,
            "size": size,
        })
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/files")
@login_required
def list_files():
    bucket_filter = request.args.get("bucket", None)
    buckets = [bucket_filter] if bucket_filter else list(BUCKET_MAP.values())
    user = session["user"]
    is_admin = (user == "admin")

    result = []
    client = mc.get_client()
    for bucket in buckets:
        try:
            # If not admin, only list objects starting with user/
            prefix = "" if is_admin else f"{user}/"
            objects = client.list_objects(bucket, prefix=prefix, recursive=True)
            for obj in objects:
                name = obj.object_name
                # For regular users, strip the username/ prefix from the display name
                display_name = name[len(prefix):] if not is_admin else name
                if not display_name: continue # Skip the folder object itself if empty
                
                result.append({
                    "name": display_name,
                    "full_path": name, # Keep full path for delete/download
                    "size": obj.size,
                    "last_modified": obj.last_modified.isoformat() if obj.last_modified else None,
                    "bucket": bucket,
                    "is_image": _is_image(name),
                    "owner": name.split("/")[0] if is_admin else user
                })
        except S3Error:
            continue

    return jsonify(result)


@app.route("/api/download/<bucket>/<path:filename>")
@login_required
def download(bucket, filename):
    user = session["user"]
    # Verify ownership unless admin
    if user != "admin" and not filename.startswith(f"{user}/"):
        return jsonify({"error": "Access denied"}), 403
    
    try:
        client = mc.get_client()
        url = client.presigned_get_object(bucket, filename, expires=timedelta(hours=1))
        return jsonify({"url": url})
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/delete/<bucket>/<path:filename>", methods=["DELETE"])
@login_required
def delete(bucket, filename):
    user = session["user"]
    if user != "admin" and not filename.startswith(f"{user}/"):
        return jsonify({"error": "Access denied"}), 403

    try:
        client = mc.get_client()
        client.remove_object(bucket, filename)
        return jsonify({"message": f"'{filename}' deleted successfully"})
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/preview/<bucket>/<path:filename>")
@login_required
def preview(bucket, filename):
    """Return presigned URL for image preview."""
    if not _is_image(filename):
        return jsonify({"error": "Not an image"}), 400
    try:
        client = mc.get_client()
        url = client.presigned_get_object(bucket, filename, expires=timedelta(minutes=30))
        return jsonify({"url": url})
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/versions/<bucket>/<path:filename>")
@login_required
def versions(bucket, filename):
    """List object versions (requires versioning enabled on bucket)."""
    try:
        client = mc.get_client()
        vers = list(client.list_objects(bucket, prefix=filename, include_version=True))
        result = []
        for v in vers:
            result.append({
                "version_id": v.version_id,
                "last_modified": v.last_modified.isoformat() if v.last_modified else None,
                "size": v.size,
                "is_latest": v.is_latest,
            })
        return jsonify(result)
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/folder/create", methods=["POST"])
@login_required
def create_folder():
    """Create a folder (S3-style: upload a zero-byte object with trailing slash)."""
    data = request.get_json()
    folder_name = data.get("folder", "").strip().strip("/")
    bucket = data.get("bucket", mc.get_default_bucket())

    if not folder_name:
        return jsonify({"error": "Folder name required"}), 400

    object_name = f"{folder_name}/"
    try:
        client = mc.get_client()
        client.put_object(bucket, object_name, io.BytesIO(b""), length=0)
        return jsonify({"message": f"Folder '{folder_name}' created", "bucket": bucket})
    except S3Error as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/stats")
@login_required
def stats():
    """Return storage stats per bucket (scoped to user)."""
    user = session["user"]
    is_admin = (user == "admin")
    prefix = "" if is_admin else f"{user}/"
    
    client = mc.get_client()
    result = {}
    for label, bucket in BUCKET_MAP.items():
        total_size = 0
        count = 0
        try:
            for obj in client.list_objects(bucket, prefix=prefix, recursive=True):
                total_size += obj.size or 0
                count += 1
        except S3Error:
            pass
        result[label] = {"count": count, "total_size": total_size}
    return jsonify(result)


# ─── Frontend ────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _is_image(filename: str) -> bool:
    return filename.lower().rsplit(".", 1)[-1] in {"jpg", "jpeg", "png", "gif", "webp"}


# ─── Startup ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    try:
        ensure_all_buckets()
    except Exception as e:
        print(f"Warning: Could not connect to MinIO. File operations will fail. Error: {e}")
    app.run(debug=True, port=5000)


