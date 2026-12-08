# Loaded by the Dockerfile CMD (--config gunicorn.conf.py).


def post_fork(server, worker):
    # The StageX base uses musl, whose default thread stack (~128 KB) is far
    # smaller than glibc's 8 MB. Deep Django request stacks overflowed it in
    # the gthread request threads and the workers died with SIGSEGV. Must be
    # set before the worker starts its thread pool.
    import threading

    threading.stack_size(8 * 1024 * 1024)
