import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import attachments as attachments_api
from app.core.storage import LocalStorageBackend, S3R2StorageBackend, parse_s3_uri, reset_storage
from app.models import Ticket, TicketDocument, User
from test_release1_part2 import PNG, attachments_http, new_ticket, upload  # noqa: F401


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str | None]] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None) -> None:
        self.objects[(Bucket, Key)] = (Body, ContentType)

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        if (Bucket, Key) not in self.objects:
            raise KeyError(Key)
        data, _ = self.objects[(Bucket, Key)]
        return {"Body": io.BytesIO(data)}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        if (Bucket, Key) not in self.objects:
            raise KeyError(Key)
        return {"ContentLength": len(self.objects[(Bucket, Key)][0])}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)


def _make_fake_s3(bucket: str = "test-bucket") -> S3R2StorageBackend:
    backend = S3R2StorageBackend.__new__(S3R2StorageBackend)
    backend.bucket = bucket
    backend.endpoint_url = "https://r2.example.invalid"
    backend.client = FakeS3Client()
    return backend


def test_parse_s3_uri_rejects_traversal_and_malformed_uris() -> None:
    assert parse_s3_uri("s3://bucket/tickets/12/file.png") == ("bucket", "tickets/12/file.png")
    assert parse_s3_uri("s3://bucket/..//secret") is None
    assert parse_s3_uri("s3://bucket/") is None
    assert parse_s3_uri("s3:///key") is None
    assert parse_s3_uri("/tmp/local.png") is None


def test_s3_and_local_storage_backends_roundtrip(tmp_path) -> None:
    reset_storage()
    local = LocalStorageBackend(root=tmp_path)
    saved_path = local.save("tickets/1/hello.txt", b"hello")
    assert saved_path.endswith("hello.txt")
    assert local.exists("tickets/1/hello.txt") is True
    assert local.read("tickets/1/hello.txt") == b"hello"
    assert local.delete("tickets/1/hello.txt") is True
    assert local.exists("tickets/1/hello.txt") is False

    s3 = _make_fake_s3("r2-bucket")
    uri = s3.save("tickets/2/shot.png", PNG, content_type="image/png")
    assert uri == "s3://r2-bucket/tickets/2/shot.png"
    assert s3.exists("tickets/2/shot.png") is True
    assert s3.read("tickets/2/shot.png") == PNG
    assert s3.client.objects[("r2-bucket", "tickets/2/shot.png")][1] == "image/png"
    assert s3.delete("tickets/2/shot.png") is True
    assert s3.exists("tickets/2/shot.png") is False


def test_remote_document_rejects_wrong_bucket_uri(monkeypatch) -> None:
    s3 = _make_fake_s3("expected-bucket")
    s3.save("tickets/1/shot.png", PNG)
    monkeypatch.setattr(attachments_api, "get_storage", lambda: s3)

    doc_ok = TicketDocument(id=1, ticket_id=1, filename="shot.png", path="s3://expected-bucket/tickets/1/shot.png", content_type="image/png", size_bytes=len(PNG))
    doc_other_bucket = TicketDocument(id=2, ticket_id=1, filename="shot.png", path="s3://other-bucket/tickets/1/shot.png", content_type="image/png", size_bytes=len(PNG))
    ticket = Ticket(id=1, entity_id=1, title="T", description="D", type="INCIDENT", status="NEW", priority=3)

    assert attachments_api._is_document_available(doc_ok) is True
    assert attachments_api._read_remote_document(doc_ok, ticket) == PNG
    assert attachments_api._is_document_available(doc_other_bucket) is False
    with pytest.raises(HTTPException) as exc:
        attachments_api._read_remote_document(doc_other_bucket, ticket)
    assert exc.value.status_code == 404


@pytest.mark.docker_integration
@pytest.mark.asyncio
async def test_upload_list_download_and_preview_via_s3_storage(attachments_http, monkeypatch) -> None:
    s3 = _make_fake_s3("prod-r2")
    monkeypatch.setattr(attachments_api, "get_storage", lambda: s3)

    ticket_id = await new_ticket(attachments_http)
    res = await upload(attachments_http, ticket_id, "capture.png", PNG, user="A_requester", mime="image/png")
    assert res.status_code == 201, res.text
    payload = res.json()
    assert payload["previewable"] is True
    assert payload["file_missing"] is False
    doc_id = payload["id"]

    # Confirm DB stores s3:// URI and object exists in S3 client
    stored_uri = await attachments_http["db"].scalar(
        attachments_api.select(TicketDocument.path).where(TicketDocument.id == doc_id)
    )
    assert stored_uri is not None and stored_uri.startswith(f"s3://prod-r2/tickets/{ticket_id}/")

    attachments_http["state"]["user"] = attachments_http["users"]["A_requester"]
    listed = await attachments_http["client"].get(f"/api/v1/tickets/{ticket_id}/documents")
    assert listed.status_code == 200
    assert listed.json()[0]["previewable"] is True
    assert listed.json()[0]["file_missing"] is False

    dl = await attachments_http["client"].get(f"/api/v1/tickets/{ticket_id}/documents/{doc_id}")
    assert dl.status_code == 200
    assert dl.content == PNG
    assert dl.headers["x-content-type-options"] == "nosniff"

    pv = await attachments_http["client"].get(f"/api/v1/tickets/{ticket_id}/documents/{doc_id}/preview")
    assert pv.status_code == 200
    assert pv.headers["content-type"] == "image/png"
    assert pv.content == PNG
