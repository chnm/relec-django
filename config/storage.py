from storages.backends.s3 import S3Storage


class MediaStorage(S3Storage):
    def get_object_parameters(self, name):
        params = super().get_object_parameters(name)
        # mimetypes maps .csv.gz to text/csv + Content-Encoding: gzip, so browsers
        # would silently unzip the bulk download and save plain CSV as .csv.gz.
        if name.endswith(".gz"):
            params.setdefault("ContentType", "application/gzip")
        return params
