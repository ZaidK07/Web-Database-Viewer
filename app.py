import datetime
import decimal
import ipaddress
import os
import uuid

from dotenv import load_dotenv
from flask import Flask, request
from flask.json.provider import DefaultJSONProvider
from flask_cors import CORS

from routes.profiles import profiles_bp
from routes.databases import databases_bp
from routes.sqlite_viewer import sqlite_bp
from routes.history import history_bp
from services.paths import get_resource_dir, is_frozen
from services.profiles import init_profiles_db
from services.query_history import init_history_table

RESOURCE_DIR = get_resource_dir()
load_dotenv()
app = Flask(
    __name__,
    template_folder=os.path.join(RESOURCE_DIR, 'templates'),
    static_folder=os.path.join(RESOURCE_DIR, 'static'),
)
CORS(app)


@app.after_request
def add_static_cache_headers(response):
    path = request.path
    if path.startswith('/static/'):
        if path.startswith(('/static/vendor/', '/static/fonts/')):
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        elif is_frozen():
            response.headers['Cache-Control'] = 'public, max-age=86400'
    return response


class DatabaseJSONProvider(DefaultJSONProvider):
    def default(self, obj):
        if isinstance(obj, decimal.Decimal):
            return str(obj)
        if isinstance(obj, (datetime.date, datetime.datetime, datetime.time)):
            return obj.isoformat()
        if isinstance(obj, datetime.timedelta):
            return str(obj)
        if isinstance(obj, uuid.UUID):
            return str(obj)
        if isinstance(obj, (ipaddress.IPv4Address, ipaddress.IPv6Address,
                            ipaddress.IPv4Network, ipaddress.IPv6Network)):
            return str(obj)
        if isinstance(obj, memoryview):
            return bytes(obj).decode('utf-8', errors='replace')
        if isinstance(obj, bytes):
            return obj.decode('utf-8', errors='replace')
        return super().default(obj)


app.json = DatabaseJSONProvider(app)

# Ensure database tables initialized
init_profiles_db()
init_history_table()


@app.context_processor
def inject_profile_context():
    return {'profile_name': request.view_args.get('profile_name', '') if request.view_args else ''}


# Register Blueprints
app.register_blueprint(profiles_bp)
app.register_blueprint(databases_bp)
app.register_blueprint(sqlite_bp)
app.register_blueprint(history_bp)


if __name__ == '__main__':
    app.run(debug=False, port=10992)
