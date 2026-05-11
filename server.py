import os, json, subprocess, secrets, pathlib
from flask import Flask, request, jsonify, send_from_directory, Response, make_response, stream_with_context
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
import anthropic
_env_path = pathlib.Path(__file__).resolve().parent / '.env'
if _env_path.exists():
    for _line in _env_path.read_text().splitlines():
        if '=' in _line and not _line.startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ[_k.strip()] = _v.strip()
print(f"API key loaded: {'yes' if os.environ.get('ANTHROPIC_API_KEY') else 'NO - check .env'}")

SITE_DIR = pathlib.Path('/Users/matt/springhill-website').resolve()
app = Flask(__name__, static_folder='public')

SESSION_SECRET = secrets.token_hex(32)
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'springhill2026')
client = anthropic.Anthropic(api_key=os.environ.get('ANTHROPIC_API_KEY'))

TOOLS = [
    {
        "name": "list_files",
        "description": "List all HTML and CSS files in the Springhill website",
        "input_schema": {"type": "object", "properties": {}, "required": []}
    },
    {
        "name": "read_file",
        "description": "Read the contents of a file in the website",
        "input_schema": {
            "type": "object",
            "properties": {"filename": {"type": "string", "description": "Filename relative to site root e.g. index.html"}},
            "required": ["filename"]
        }
    },
    {
        "name": "write_file",
        "description": "Write content to a file, replacing it entirely. Always read the file first.",
        "input_schema": {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "content": {"type": "string", "description": "Full file content to write"}
            },
            "required": ["filename", "content"]
        }
    },
    {
        "name": "git_push",
        "description": "Commit all changes and push to GitHub, triggering a Vercel deploy",
        "input_schema": {
            "type": "object",
            "properties": {"message": {"type": "string", "description": "Commit message"}},
            "required": ["message"]
        }
    }
]

SYSTEM_PROMPT = """You are an AI assistant managing the Springhill Shopping Centre website — a static HTML site hosted on Vercel via GitHub at /Users/matt/springhill-website.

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
3. Write the updated file
4. Tell the user what changed
5. Ask if they want to push to GitHub to deploy"""


def execute_tool(name, input_data):
    try:
        if name == 'list_files':
            files = sorted([
                str(p.relative_to(SITE_DIR))
                for p in SITE_DIR.rglob('*')
                if p.suffix in ('.html', '.css') and '.git' not in p.parts
            ])
            return {"files": files}

        if name == 'read_file':
            path = (SITE_DIR / input_data['filename']).resolve()
            if not str(path).startswith(str(SITE_DIR)):
                raise ValueError("Path traversal not allowed")
            return {"content": path.read_text('utf-8')}

        if name == 'write_file':
            path = (SITE_DIR / input_data['filename']).resolve()
            if not str(path).startswith(str(SITE_DIR)):
                raise ValueError("Path traversal not allowed")
            path.write_text(input_data['content'], 'utf-8')
            return {"ok": True, "message": f"Written {input_data['filename']}"}

        if name == 'git_push':
            subprocess.run(['git', 'add', '-A'], cwd=SITE_DIR, check=True)
            subprocess.run(['git', 'commit', '-m', input_data['message']], cwd=SITE_DIR, check=True)
            subprocess.run(['git', 'push', 'origin', 'main'], cwd=SITE_DIR, check=True)
            return {"ok": True, "message": "Pushed to GitHub — Vercel deploying now."}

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
    dest = SITE_DIR / 'photos' / filename
    file.save(dest)
    return jsonify({"ok": True, "filename": filename, "path": f"photos/{filename}"})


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
    app.run(port=port, debug=False)
