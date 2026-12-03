from app.conf.app_config import app_config

key = app_config.api.api_key
print("repr=", repr(key), "len=", len(key), "truthy=", bool(key))