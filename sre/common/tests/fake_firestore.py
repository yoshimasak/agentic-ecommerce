"""An in-memory Firestore API under the real client classes.

``fake_client()`` returns a real ``firestore.Client`` whose RPCs are answered from a
dict. The code under test, ``DocumentReference.get``, ``Transaction``, ``WriteBatch``
and the write protobufs they build all run for real, so misusing the client API (a
read after a write, a transform that does not exist, a generator read as a snapshot)
fails in a unit test. Contention is not modelled; ``abort_commits`` makes the next
commits fail with ``Aborted`` the way a lost optimistic race does.
"""

import copy
from collections.abc import Iterator
from typing import Any

from google.api_core import exceptions
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore
from google.cloud.firestore_v1 import _helpers
from google.cloud.firestore_v1.field_path import FieldPath
from google.cloud.firestore_v1.types import document, write
from google.cloud.firestore_v1.types import firestore as api
from google.protobuf import timestamp_pb2

_MISSING = object()


def _now() -> timestamp_pb2.Timestamp:
    now = timestamp_pb2.Timestamp()
    now.GetCurrentTime()
    return now


def _get(data: Any, parts: tuple[str, ...]) -> Any:
    for part in parts:
        if not isinstance(data, dict) or part not in data:
            return _MISSING
        data = data[part]
    return data


def _set(data: dict, parts: tuple[str, ...], value: Any) -> None:
    for part in parts[:-1]:
        if not isinstance(data.get(part), dict):
            data[part] = {}
        data = data[part]
    data[parts[-1]] = value


def _delete(data: dict, parts: tuple[str, ...]) -> None:
    parent = _get(data, parts[:-1])
    if isinstance(parent, dict):
        parent.pop(parts[-1], None)


class FakeFirestoreApi:
    """Answers the Firestore RPCs the store uses from ``docs`` (path -> data)."""

    def __init__(self, client: firestore.Client) -> None:
        self._client = client
        self.docs: dict[str, dict[str, Any]] = {}
        self.abort_commits = 0
        self.commit_calls = 0

    def begin_transaction(self, request, metadata=None, **kwargs):
        return api.BeginTransactionResponse(transaction=b"fake-transaction")

    def rollback(self, request, metadata=None, **kwargs) -> None:
        return None

    def batch_get_documents(
        self, request, metadata=None, **kwargs
    ) -> Iterator[api.BatchGetDocumentsResponse]:
        now = _now()
        responses = []
        for name in request["documents"]:
            if name in self.docs:
                found = self._document(name, now)
                responses.append(
                    api.BatchGetDocumentsResponse(found=found, read_time=now)
                )
            else:
                responses.append(
                    api.BatchGetDocumentsResponse(missing=name, read_time=now)
                )
        return iter(responses)

    def run_query(
        self, request, metadata=None, **kwargs
    ) -> Iterator[api.RunQueryResponse]:
        query = request["structured_query"]
        if query.where or len(query.from_) != 1 or query.from_[0].all_descendants:
            raise NotImplementedError("only plain collection listings")
        prefix = f"{request['parent']}/{query.from_[0].collection_id}/"
        names = sorted(
            name
            for name in self.docs
            if name.startswith(prefix) and "/" not in name[len(prefix) :]
        )
        now = _now()
        return iter(
            api.RunQueryResponse(document=self._document(name, now), read_time=now)
            for name in names
        )

    def commit(self, request, metadata=None, **kwargs) -> api.CommitResponse:
        self.commit_calls += 1
        if self.abort_commits:
            self.abort_commits -= 1
            raise exceptions.Aborted("fake contention")
        docs = copy.deepcopy(self.docs)
        for one in request["writes"]:
            self._apply(docs, one)
        self.docs = docs
        now = _now()
        results = [write.WriteResult(update_time=now) for _ in request["writes"]]
        return api.CommitResponse(write_results=results, commit_time=now)

    def _document(self, name: str, now: timestamp_pb2.Timestamp) -> document.Document:
        fields = _helpers.encode_dict(self.docs[name])
        return document.Document(
            name=name, fields=fields, create_time=now, update_time=now
        )

    def _apply(self, docs: dict[str, dict[str, Any]], one: write.Write) -> None:
        pb = one._pb
        operation = pb.WhichOneof("operation")
        name = pb.delete if operation == "delete" else one.update.name
        if pb.HasField("current_document"):
            if pb.current_document.WhichOneof("condition_type") != "exists":
                raise NotImplementedError("only exists preconditions")
            if pb.current_document.exists and name not in docs:
                raise exceptions.NotFound(f"No document to update: {name}")
            if not pb.current_document.exists and name in docs:
                raise exceptions.AlreadyExists(f"Document already exists: {name}")
        if operation == "delete":
            docs.pop(name, None)
            return
        if operation != "update":
            raise NotImplementedError(operation)
        fields = _helpers.decode_dict(one.update.fields, self._client)
        if pb.HasField("update_mask"):
            doc = docs.setdefault(name, {})
            for path in one.update_mask.field_paths:
                parts = tuple(FieldPath.from_api_repr(path).parts)
                value = _get(fields, parts)
                if value is _MISSING:
                    _delete(doc, parts)
                else:
                    _set(doc, parts, value)
        else:
            docs[name] = fields
        for transform in one.update_transforms:
            self._transform(docs[name], transform)

    def _transform(
        self, doc: dict, transform: write.DocumentTransform.FieldTransform
    ) -> None:
        parts = tuple(FieldPath.from_api_repr(transform.field_path).parts)
        current = _get(doc, parts)
        kind = transform._pb.WhichOneof("transform_type")
        if kind == "increment":
            base = current if isinstance(current, int | float) else 0
            _set(
                doc,
                parts,
                base + _helpers.decode_value(transform.increment, self._client),
            )
        elif kind == "append_missing_elements":
            items = list(current) if isinstance(current, list) else []
            for value in transform.append_missing_elements.values:
                item = _helpers.decode_value(value, self._client)
                if item not in items:
                    items.append(item)
            _set(doc, parts, items)
        else:
            raise NotImplementedError(kind)


def fake_client() -> tuple[firestore.Client, FakeFirestoreApi]:
    client = firestore.Client(
        project="fake-project", credentials=AnonymousCredentials(), database="fake-db"
    )
    fake = FakeFirestoreApi(client)
    client._firestore_api_internal = fake
    return client, fake
