from flask import Blueprint

public_portal_bp = Blueprint("public_portal", __name__)

from . import routes  # noqa
