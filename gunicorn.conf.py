# Gunicorn settings for the app container (Dockerfile CMD: --config gunicorn.conf.py).
# Command-line flags override these, so keep every setting here.
import threading

bind = "0.0.0.0:8000"
# Three workers of four threads: each pod holds at most 12 persistent DB
# connections, and the app's 2Gi memory limit is sized for three workers.
workers = 3
worker_class = "gthread"
threads = 4
# Recycle workers often: serializing a 5000-record religious-bodies API page
# grows a worker by ~200 MB that stays until the worker exits, and at ~17
# requests a minute per worker 50 requests is about three minutes.
max_requests = 50
max_requests_jitter = 10
accesslog = "-"
# No control socket: it needs a writable $HOME, and nothing here uses gunicornc.
control_socket_disable = True


def post_fork(server, worker):
    # The StageX base uses musl, whose default thread stack (~128 KB) is far
    # smaller than glibc's 8 MB. Deep Django request stacks overflowed it in
    # the gthread request threads and the workers died with SIGSEGV. Must be
    # set before the worker starts its thread pool. Covers only threads
    # Python starts; threads a C extension starts itself keep musl's default.
    # Never call threading.stack_size() with no argument to read the value:
    # that sets it back to 0 (the musl default) and undoes this.
    threading.stack_size(8 * 1024 * 1024)
