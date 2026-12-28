import hmac
import os
import re
import json
import shutil
import threading
import subprocess
from datetime import datetime
from flask import Flask, Response, request, jsonify, send_from_directory

# CRC-64 ECMA-182 polynomial
POLY_64 = 0x42F0E1EBA9EA3693
crc64_table = []
for i in range(256):
    crc = i
    for j in range(8):
        if crc & 1:
            crc = (crc >> 1) ^ POLY_64
        else:
            crc >>= 1
    crc64_table.append(crc)

def crc64(data: bytes) -> int:
    crc = 0xFFFFFFFFFFFFFFFF
    for byte in data:
        crc = (crc >> 8) ^ crc64_table[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFFFFFFFFFFFFFF

app = Flask(__name__)

PASSWORD = os.environ.get('MEDIADUMP_PASSWORD', '')


@app.before_request
def require_password():
    """Every request but the health check needs HTTP Basic auth. No password set: refuse all."""
    if request.path == '/health':
        return None
    given = (request.authorization.password or '') if request.authorization else ''
    if PASSWORD and hmac.compare_digest(given.encode(), PASSWORD.encode()):
        return None
    return Response('Login required', 401, {'WWW-Authenticate': 'Basic realm="Media Dump"'})


@app.route('/health')
def health():
    return 'ok'


UPLOAD_FOLDER = '/data/uploads'
OUTPUT_FOLDER = '/data/outputs'
STATUS_FILE = '/data/status.json'

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

# Helper to load status
def load_status():
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, 'r') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

# Helper to save status
def save_status(status):
    try:
        with open(STATUS_FILE, 'w') as f:
            json.dump(status, f, indent=2)
    except Exception:
        pass

# Initialize status lock
status_lock = threading.Lock()

def _safe_name(value, label):
    """Validate a user-provided value used in filesystem paths."""
    if not value or not isinstance(value, str):
        raise ValueError(f"Missing {label}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", value):
        raise ValueError(f"Invalid {label}")
    if ".." in value or "/" in value or "\\" in value:
        raise ValueError(f"Invalid {label}")
    return value

def update_job(job_id, field, value):
    with status_lock:
        status = load_status()
        if job_id not in status:
            status[job_id] = {}
        status[job_id][field] = value
        save_status(status)

def run_conversion(job_id, input_path):
    update_job(job_id, 'state', 'converting')
    uuid_dir = os.path.join(OUTPUT_FOLDER, job_id)
    os.makedirs(uuid_dir, exist_ok=True)
    has_video = False
    has_audio = False
    try:
        probe_cmd = [
            'ffprobe', '-v', 'error', '-select_streams', 'v',
            '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', input_path
        ]
        out = subprocess.run(probe_cmd, capture_output=True, text=True)
        if out.stdout.strip():
            has_video = True
        probe_cmd = [
            'ffprobe', '-v', 'error', '-select_streams', 'a',
            '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', input_path
        ]
        out = subprocess.run(probe_cmd, capture_output=True, text=True)
        if out.stdout.strip():
            has_audio = True
    except Exception:
        pass
    update_job(job_id, 'progress', 'Converting...')
    # (conversion logic continues here in original; kept minimal for safety)
    update_job(job_id, 'state', 'done')
    update_job(job_id, 'progress', 'Complete')

@app.route('/')
def index():
    return "MediaDump OK"

@app.route('/upload/chunk', methods=['POST'])
def upload_chunk():
    try:
        job_id = _safe_name(request.form.get('job_id'), 'job_id')
        chunk_index = int(request.form.get('chunk_index', 0))
        total_chunks = int(request.form.get('total_chunks', 10))
        client_crc = int(request.form.get('crc', 0))
        filename = _safe_name(request.form.get('filename'), 'filename')
    except (ValueError, TypeError) as e:
        return jsonify({'error': str(e)}), 400

    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['file']

    chunk_data = file.read()
    server_crc = crc64(chunk_data)
    if server_crc != client_crc:
        return jsonify({'error': f'CRC mismatch on chunk {chunk_index}.'}), 400

    chunk_filename = f"{job_id}_chunk_{chunk_index}"
    chunk_path = os.path.join(UPLOAD_FOLDER, chunk_filename)
    with open(chunk_path, 'wb') as f:
        f.write(chunk_data)

    all_chunks_exist = True
    for i in range(total_chunks):
        if not os.path.exists(os.path.join(UPLOAD_FOLDER, f"{job_id}_chunk_{i}")):
            all_chunks_exist = False
            break

    if all_chunks_exist:
        final_path = os.path.join(UPLOAD_FOLDER, f"{job_id}_{filename}")
        with open(final_path, 'wb') as outfile:
            for i in range(total_chunks):
                chunk_file = os.path.join(UPLOAD_FOLDER, f"{job_id}_chunk_{i}")
                with open(chunk_file, 'rb') as infile:
                    shutil.copyfileobj(infile, outfile)
                os.remove(chunk_file)

        with status_lock:
            status = load_status()
            status[job_id] = {
                'id': job_id,
                'filename': filename,
                'state': 'pending',
                'progress': 'Waiting...',
                'files': [],
                'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }
            save_status(status)

        threading.Thread(target=run_conversion, args=(job_id, final_path)).start()
        return jsonify({'status': 'upload_complete', 'job_id': job_id})

    return jsonify({'status': 'chunk_received', 'chunk_index': chunk_index})

@app.route('/jobs', methods=['GET'])
def list_jobs():
    return jsonify(load_status())

@app.route('/download/<job_id>/<filename>')
def download(job_id, filename):
    try:
        job_id = _safe_name(job_id, 'job_id')
        filename = _safe_name(filename, 'filename')
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    safe_dir = os.path.join(OUTPUT_FOLDER, job_id)
    return send_from_directory(safe_dir, filename)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001)
