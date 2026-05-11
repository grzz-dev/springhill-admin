import os, json, secrets, pathlib, base64
from flask import Flask, request, jsonify, send_from_directory, Response, make_response, stream_with_context
from werkzeug.utils import secure_filename
import anthropic, requests as req

_env_path = pathlib.Path(__file__).resolve().parent / '.env'
if _env_path.exists():
    for _line in _env_path.read_text().splitlines():
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            if not os.environ.get(_k.strip()):
                os.environ[_k.strip()] = _v.strip()

GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN', '')
GITHUB_REPO  = os.environ.get('GITHUB_REPO', 'grzz-dev/springhill')
GITHUB_BRANCH = os.environ.get('GITHUB_BRANCH', 'main')
GH_API = 'https://api.github.com'
GH_HEADERS = {
    'Authorization': f'token {GITHUB_TOKEN}',
    'Accept': 'application/vnd.github.v3+json'
}

app = Flask(__name__, static_folder='public')
SESSION_SECRET = secrets.token_hex(32)
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'springhill2026')
client = anthropic.Anthropic(api_key=os.environ.get('ANTHROPIC_API_KEY'))

print(f"API key: {'✓' if os.environ.get('ANTHROPIC_API_KEY') else '✗ missing'}")
print(f"GitHub token: {'✓' if GITHUB_TOKEN else '✗ missing'}")
print(f"Repo: {GITHUB_REPO} @ {GITHUB_BRANCH}")

TOOLS = [
    {
        "name": "list_files",
        "description": "List all HTML and CSS files in the Springhill website repo",
        "input_schema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "read_file",
        "description": "Read the contents of a file from the GitHub repo",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "Path relative to repo root, e.g. index.html or stores/coles.html"}
            },
            "required": ["filename"]
        }
    },
    {
        "name": "write_file",
        "description": "Write content to a file and commit it to GitHub. This automatically deploys to Vercel. Always read the file first.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "content": {"type": "string", "description": "Full file content"},
                "commit_message": {"type": "string", "description": "Short commit message describing the change"}
            },
            "required": ["filename", "content", "commit_message"]
        }
    }
]

SYSTEM_PROMPT = """You are an AI assistant managing the Springhill Shopping Centre website — a static HTML site hosted on Vercel, with source in GitHub repo grzz-dev/springhill.

Site structure:
- index.html (homepage with hero, stores grid, contact form in footer)
- centre-info.html, contact.html, terms-and-conditions.html, privacy-policy.html
- Store pages: coles.html, chemist-warehouse.html, urban-chill.html, liquorland.html, pizza-fellas.html, etc.
- photos/ — hero and store images | logos/ — store logos

Design tokens (CSS variables used across all pages):
- --sh-green: #2D6A4F | --sh-green-deep: #1B4332
- --sh-cream: #F4EFE6 | --sh-bone: #EAE3D2 | --sh-ink: #1A1F1B
- Fonts: Cormorant Garamond (serif headings), Manrope (sans body/UI)
- No italics — all font-style: normal
- Formspree endpoint: https://formspree.io/f/xpqbkajn
- Footer links: Privacy Policy · Terms & Conditions · Contact

When making changes:
1. Read the relevant file(s) first
2. Make minimal, targeted edits
3. Write the file with a clear commit message — this immediately deploys to Vercel
4. Confirm what you changed to the user"""


def gh_get_file(filename):
    r = req.get(f"{GH_API}/repos/{GITHUB_REPO}/contents/{filename}",
                params={"ref": GITHUB_BRANCH}, headers=GH_HEADERS)
    if r.status_code == 404:
        return None, None
    r.raise_for_status()
    data = r.json()
    content = base64.b64decode(data['content']).decode('utf-8')
    return content, data['sha']


def gh_put_file(filename, content, commit_message, sha=None, binary=False):
    if binary:
        encoded = base64.b64encode(content).decode('ascii')
    else:
        encoded = base64.b64encode(content.encode('utf-8')).decode('ascii')
    payload = {
        'message': commit_message,
        'content': encoded,
        'branch': GITHUB_BRANCH
    }
    if sha:
        payload['sha'] = sha
    r = req.put(f"{GH_API}/repos/{GITHUB_REPO}/contents/{filename}",
                json=payload, headers=GH_HEADERS)
    r.raise_for_status()
    return r.json()


def execute_tool(name, input_data):
    try:
        if name == 'list_files':
            r = req.get(f"{GH_API}/repos/{GITHUB_REPO}/git/trees/{GITHUB_BRANCH}",
                        params={"recursive": "1"}, headers=GH_HEADERS)
            r.raise_for_status()
            files = sorted([
                item['path'] for item in r.json().get('tree', [])
                if item['type'] == 'blob' and
                   (item['path'].endswith('.html') or item['path'].endswith('.css'))
            ])
            return {"files": files}

        if name == 'read_file':
            content, sha = gh_get_file(input_data['filename'])
            if content is None:
                return {"error": f"{input_data['filename']} not found"}
            return {"content": content}

        if name == 'write_file':
            _, sha = gh_get_file(input_data['filename'])
            gh_put_file(input_data['filename'], input_data['content'],
                        input_data.get('commit_message', 'Update via Springhill Admin'), sha)
            return {"ok": True, "message": f"Committed and deployed: {input_data['filename']}"}

        raise ValueError(f"Unknown tool: {name}")
    except Exception as e:
        return {"error": str(e)}


def is_authenticated():
    return request.cookies.get('session') == SESSION_SECRET


@app.route('/')
def index():
    return send_from_directory('public', 'index.html')


@app.route('/api/me')
def me():
    return jsonify({"authenticated": is_authenticated()})


@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json()
    if data.get('password') == ADMIN_PASSWORD:
        resp = make_response(jsonify({"ok": True}))
        resp.set_cookie('session', SESSION_SECRET, httponly=True, samesite='Strict')
        return resp
    return jsonify({"error": "Incorrect password"}), 401


@app.route('/api/logout', methods=['POST'])
def logout():
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie('session')
    return resp


ALLOWED_EXTENSIONS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'svg'}

@app.route('/api/upload', methods=['POST'])
def upload():
    if not is_authenticated():
        return jsonify({"error": "Unauthorised"}), 401
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files['file']
    if not file.filename:
        return jsonify({"error": "No filename"}), 400
    ext = file.filename.rsplit('.', 1)[-1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"error": f"File type .{ext} not allowed"}), 400
    filename = secure_filename(file.filename)
    gh_path = f"photos/{filename}"
    binary = file.read()
    _, sha = gh_get_file(gh_path)
    gh_put_file(gh_path, binary, f"Upload {filename} via admin", sha, binary=True)
    return jsonify({"ok": True, "filename": filename, "path": gh_path})


@app.route('/api/chat', methods=['POST'])
def chat():
    if not is_authenticated():
        return jsonify({"error": "Unauthorised"}), 401

    messages = request.get_json().get('messages', [])

    @stream_with_context
    def generate():
        try:
            msgs = messages
            while True:
                response = client.messages.create(
                    model='claude-opus-4-7',
                    max_tokens=8192,
                    system=SYSTEM_PROMPT,
                    tools=TOOLS,
                    messages=msgs
                )

                tool_results = []
                for block in response.content:
                    if block.type == 'text':
                        yield f"data: {json.dumps({'type': 'text', 'content': block.text})}\n\n"
                    elif block.type == 'tool_use':
                        yield f"data: {json.dumps({'type': 'tool_start', 'name': block.name, 'input': block.input})}\n\n"
                        result = execute_tool(block.name, block.input)
                        yield f"data: {json.dumps({'type': 'tool_done', 'name': block.name, 'result': result})}\n\n"
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": json.dumps(result)
                        })

                if response.stop_reason == 'end_turn' or not tool_results:
                    yield f"data: {json.dumps({'type': 'done'})}\n\n"
                    break

                msgs = msgs + [
                    {"role": "assistant", "content": [b.model_dump() for b in response.content]},
                    {"role": "user", "content": tool_results}
                ]
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no',
                             'Transfer-Encoding': 'chunked'})


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 3001))
    print(f"Springhill Admin running at http://localhost:{port}")
    app.run(host='0.0.0.0', port=port, debug=False)
