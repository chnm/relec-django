from config.storage import MediaStorage


def write_params(name):
    return MediaStorage(bucket_name="test")._get_write_parameters(name)


def test_gz_is_served_as_a_gzip_file_not_transparently_decompressed():
    params = write_params("downloads/religious-bodies.csv.gz")
    assert params["ContentType"] == "application/gzip"
    assert "ContentEncoding" not in params


def test_other_files_keep_guessed_type():
    assert write_params("downloads/religious-bodies.csv")["ContentType"] == "text/csv"
    assert "ContentEncoding" not in write_params("scans/1.jpg")
