# Names reached only by dynamic dispatch (DSL grammar, registries, litestar routing, seeds). Vulture treats
# a bare attribute/name reference here as "used". Extend when a dead-code report flags a dynamic name.
# Evaluated by vulture only (never imported).
_.on_event  # noqa
_.handle_  # noqa
_.register  # noqa
_.seed  # noqa
_.grammar  # noqa
_.resolve  # noqa
_.render_  # noqa
_.dispatch  # noqa
_.model_config  # noqa
_.__tablename__  # noqa
_.__table_args__  # noqa
