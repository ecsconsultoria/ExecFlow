def register_blueprints(app):
    from .auth          import auth_bp
    from .dashboard     import dashboard_bp
    from .clients       import clients_bp
    from .suppliers     import suppliers_bp
    from .drivers       import drivers_bp
    from .vehicles      import vehicles_bp
    from .categories    import categories_bp
    from .services      import services_bp
    from .quotes        import quotes_bp
    from .public_quotes import public_quotes_bp
    from .public_po     import public_po_bp
    from .public_so     import public_so_bp
    from .public_portal import public_portal_bp
    from .short_links   import short_links_bp
    from .interpret     import interpret_bp
    from .financial     import financial_bp
    from .reports       import reports_bp
    from .dispatch         import dispatch_bp
    from .orders           import orders_bp
    from .purchase_orders  import purchase_orders_bp
    from .users         import users_bp
    from .roles         import roles_bp
    from .audit         import audit_bp

    app.register_blueprint(auth_bp,             url_prefix="/auth")
    app.register_blueprint(dashboard_bp,        url_prefix="/")
    app.register_blueprint(clients_bp,          url_prefix="/clients")
    app.register_blueprint(suppliers_bp,        url_prefix="/suppliers")
    app.register_blueprint(drivers_bp,          url_prefix="/drivers")
    app.register_blueprint(vehicles_bp,         url_prefix="/vehicles")
    app.register_blueprint(categories_bp,       url_prefix="/categories")
    app.register_blueprint(services_bp,         url_prefix="/services")
    app.register_blueprint(quotes_bp,           url_prefix="/quotes")
    app.register_blueprint(public_quotes_bp,    url_prefix="/q")
    app.register_blueprint(public_po_bp,        url_prefix="/po-link")
    app.register_blueprint(public_so_bp,        url_prefix="/so-link")
    app.register_blueprint(public_portal_bp)   # portal: /quote, /so, /po (sem prefixo)
    app.register_blueprint(short_links_bp)
    app.register_blueprint(interpret_bp,        url_prefix="/r")
    app.register_blueprint(financial_bp,        url_prefix="/financial")
    app.register_blueprint(reports_bp,          url_prefix="/reports")
    app.register_blueprint(dispatch_bp,         url_prefix="/dispatch")
    app.register_blueprint(orders_bp,           url_prefix="/orders")
    app.register_blueprint(purchase_orders_bp,  url_prefix="/po")
    app.register_blueprint(users_bp,            url_prefix="/users")
    app.register_blueprint(roles_bp,            url_prefix="/roles")
    app.register_blueprint(audit_bp,            url_prefix="/audit")
