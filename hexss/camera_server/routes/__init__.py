from .cameras import bp as cameras_bp
from .flows import bp as flows_bp
from .profiles import bp as profiles_bp


def register_blueprints(app) -> None:
    app.register_blueprint(cameras_bp)
    app.register_blueprint(flows_bp)
    app.register_blueprint(profiles_bp)
