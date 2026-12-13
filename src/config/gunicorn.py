bind = "localhost:8001"
# Keep library navigation available during synchronous provider calls.
workers = 3
preload_app = True
timeout = 200
max_requests = 500
max_requests_jitter = 10

accesslog = "-"
errorlog = "-"
