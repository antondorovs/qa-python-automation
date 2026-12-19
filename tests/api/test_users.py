import json
import socket
import sys
from http.client import HTTPConnection, HTTPResponse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from qa_python_lab.api_client import ApiClient


def _send_framed_request(
    connection: HTTPConnection, method: str, content_length: str, payload: bytes,
    finish_request: bool = True,
) -> HTTPResponse:
    connection.connect()
    assert connection.sock is not None
    # Send headers and payload together: an early rejection must not race a later body send.
    connection.sock.sendall(
        (f"{method} /api/users HTTP/1.0\r\nHost: localhost\r\n"
         f"Content-Type: application/json\r\nContent-Length: {content_length}\r\n\r\n")
        .encode("ascii") + payload
    )
    if finish_request:
        connection.sock.shutdown(socket.SHUT_WR)
    response = HTTPResponse(connection.sock)
    response.begin()
    return response


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS"])
@pytest.mark.parametrize(
    "content_length", ["-1", "invalid", pytest.param(str(sys.maxsize + 1), id="oversized")]
)
@pytest.mark.parametrize("finish_request", [False, True], ids=["open-writer", "eof"])
def test_discarded_body_rejects_invalid_content_length(
    base_url: str, method: str, content_length: str, finish_request: bool
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        response = _send_framed_request(
            connection, method, content_length, b"{}", finish_request=finish_request
        )
        body = response.read()
        assert response.status == 400
        assert response.headers.get_content_type() == "application/json"
        assert response.headers["Content-Length"] == str(len(body))
        assert json.loads(body) == {"error": "Invalid Content-Length"}
    finally:
        connection.close()

    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health
    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == original_health["next_user_id"]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "OPTIONS"])
def test_discarded_body_rejects_early_eof(base_url: str, method: str) -> None:
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        response = _send_framed_request(connection, method, "3", b"{}")
        assert response.status == 400
        assert json.loads(response.read()) == {"error": "Invalid Content-Length"}
    finally:
        connection.close()


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "content_length", ["-1", "-9", pytest.param(str(sys.maxsize + 1), id="oversized")]
)
@pytest.mark.parametrize("finish_request", [False, True], ids=["open-writer", "eof"])
def test_invalid_content_length_rejects_user_creation(
    base_url: str, content_length: str, finish_request: bool
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        response = _send_framed_request(
            connection, "POST", content_length,
            json.dumps({"name": "Carla", "email": "carla@example.com"}).encode("utf-8"),
            finish_request=finish_request,
        )
        body = response.read()
        assert response.status == 400
        assert response.headers.get_content_type() == "application/json"
        assert response.headers["Content-Length"] == str(len(body))
        assert json.loads(body) == {"error": "Invalid JSON"}
    finally:
        connection.close()

    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health
    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == original_health["next_user_id"]


@pytest.mark.api
@pytest.mark.contract
def test_truncated_post_body_does_not_create_user(base_url: str) -> None:
    client = ApiClient(base_url)
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body
    payload = {"name": "Carla", "email": "carla@example.com"}
    encoded = json.dumps(payload).encode("utf-8")
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        response = _send_framed_request(connection, "POST", str(len(encoded) + 1), encoded)
        assert response.status == 400
        assert json.loads(response.read()) == {"error": "Invalid JSON"}
    finally:
        connection.close()

    assert client.request("GET", "/api/users").body == users
    assert client.request("GET", "/api/health").body == health
    created = client.request("POST", "/api/users", payload)
    assert created.status == 201
    assert created.body["id"] == health["next_user_id"]


@pytest.mark.api
@pytest.mark.smoke
@pytest.mark.contract
def test_health_check_contract(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/health")
    assert response.status == 200
    assert response.body == {"status": "ok", "user_count": 2, "next_user_id": 3}


@pytest.mark.api
@pytest.mark.smoke
def test_get_existing_user(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/users/1")
    assert response.status == 200
    assert response.body == {"id": 1, "name": "Anna Smith", "email": "anna@example.com"}


@pytest.mark.api
def test_missing_user_returns_404(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/users/999")
    assert response.status == 404
    assert response.body == {"error": "User not found"}


@pytest.mark.api
@pytest.mark.contract
def test_oversized_user_id_preserves_http_contract_and_creation(base_url: str) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body

    with pytest.raises(HTTPError) as error:
        urlopen(f"{base_url}/api/users/" + "9" * 5000, timeout=5)
    with error.value as response:
        response_body = response.read()
        assert response.status == 404
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(response_body))
        assert json.loads(response_body) == {"error": "User not found"}
    assert client.request("GET", "/api/users/1").body == original_users[0]
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health

    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body == {
        "id": original_health["next_user_id"],
        "name": "Casey",
        "email": "casey@example.com",
    }
    fetched = client.request("GET", f"/api/users/{created.body['id']}")
    assert fetched.status == 200
    assert fetched.body == created.body
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
def test_list_user_contract(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/users")
    assert response.status == 200
    assert len(response.body) == 2
    for user in response.body:
        assert set(user) == {"id", "name", "email"}
        assert isinstance(user["id"], int)
        assert isinstance(user["name"], str) and user["name"]
        assert isinstance(user["email"], str) and "@" in user["email"]


@pytest.mark.api
@pytest.mark.contract
def test_list_users_honors_limit_query_parameter(base_url: str) -> None:
    client = ApiClient(base_url)

    response = client.request("GET", "/api/users?limit=1")

    assert response.status == 200
    assert response.body == [{"id": 1, "name": "Anna Smith", "email": "anna@example.com"}]


@pytest.mark.api
@pytest.mark.contract
def test_list_users_honors_offset_query_parameter(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/users?offset=1")

    assert response.status == 200
    assert response.body == [{"id": 2, "name": "Brian Miller", "email": "brian@example.com"}]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    ("query", "expected_ids"),
    [
        pytest.param("offset=00&limit=01", [1], id="zero-offset-single-user"),
        pytest.param("offset=01&limit=01", [2], id="padded-offset-and-limit"),
        pytest.param("offset=00", [1, 2], id="zero-offset-without-limit"),
    ],
)
def test_zero_padded_pagination_preserves_state(
    base_url: str, query: str, expected_ids: list[int]
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body

    response = client.request("GET", f"/api/users?{query}")

    assert response.status == 200
    assert response.body == [user for user in original_users if user["id"] in expected_ids]
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health


@pytest.mark.api
@pytest.mark.contract
def test_list_users_rejects_unknown_query_parameter(base_url: str) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body

    response = client.request("GET", "/api/users?sort=name")

    assert response.status == 400
    assert response.body == {"error": "unsupported user list query parameter"}
    assert client.request("GET", "/api/users").body == original_users


@pytest.mark.api
@pytest.mark.contract
def test_list_users_combines_offset_and_limit_after_creation(base_url: str) -> None:
    client = ApiClient(base_url)
    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body == {"id": 3, "name": "Casey", "email": "casey@example.com"}

    response = client.request("GET", "/api/users?offset=1&limit=2")

    assert response.status == 200
    assert response.body == [
        {"id": 2, "name": "Brian Miller", "email": "brian@example.com"},
        created.body,
    ]


@pytest.mark.api
@pytest.mark.contract
def test_list_users_combined_page_truncates_after_creation(base_url: str) -> None:
    client = ApiClient(base_url)
    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body == {"id": 3, "name": "Casey", "email": "casey@example.com"}

    response = client.request("GET", "/api/users?offset=2&limit=2")

    assert response.status == 200
    assert response.body == [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("offset=3", id="at-end"),
        pytest.param("offset=4&limit=2", id="past-end-with-limit"),
        pytest.param("limit=2&offset=100", id="far-past-end-reversed-order"),
    ],
)
def test_list_users_offset_at_or_past_end_returns_empty_without_changing_state(
    base_url: str, query: str
) -> None:
    client = ApiClient(base_url)
    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body

    response = client.request("GET", f"/api/users?{query}")

    assert response.status == 200
    assert response.body == []
    assert client.request("GET", "/api/users").body == users
    assert client.request("GET", "/api/health").body == health


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("offset=", id="empty"),
        pytest.param("offset=-1", id="negative"),
        pytest.param("offset=1.5", id="fractional"),
        pytest.param("offset=abc", id="non-numeric"),
        pytest.param("offset=" + "9" * 5000, id="integer-conversion-limit"),
        pytest.param("offset=%C2%B2", id="superscript-digit"),
        pytest.param("offset=%D9%A1", id="non-ascii-digit"),
        pytest.param("offset=1&offset=1", id="repeated-same"),
        pytest.param("offset=1&offset=2", id="repeated-different"),
        pytest.param("offset=1&offset=2&limit=1", id="repeated-with-limit"),
    ],
)
def test_invalid_list_offset_preserves_users_and_next_id(base_url: str, query: str) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body

    rejected = client.request("GET", f"/api/users?{query}")
    assert rejected.status == 400
    assert rejected.body == {"error": "offset must be a non-negative integer"}
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health

    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == original_health["next_user_id"]
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("limit=", id="empty"),
        pytest.param("limit=0", id="zero"),
        pytest.param("limit=00", id="zero-padded-zero"),
        pytest.param("limit=%C2%B2", id="superscript-digit"),
        pytest.param("limit=%D9%A1", id="non-ascii-digit"),
        pytest.param("limit=-1", id="negative"),
        pytest.param("limit=1.5", id="fractional"),
        pytest.param("limit=abc", id="non-numeric"),
        pytest.param("limit=" + "9" * 5000, id="integer-conversion-limit"),
        pytest.param("limit=1&limit=2", id="repeated"),
    ],
)
def test_invalid_list_limit_preserves_users_and_next_id(base_url: str, query: str) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body

    rejected = client.request("GET", f"/api/users?{query}")
    assert rejected.status == 400
    assert rejected.body == {"error": "limit must be a positive integer"}
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health

    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == original_health["next_user_id"]
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("offset=1&limit=0", id="invalid-limit-with-offset"),
        pytest.param("limit=1&limit=1&offset=1", id="repeated-same-limit-with-offset"),
    ],
)
def test_invalid_limit_after_creation_preserves_users_and_next_id(
    base_url: str, query: str
) -> None:
    client = ApiClient(base_url)
    first = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert first.status == 201
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body

    rejected = client.request("GET", f"/api/users?{query}")
    assert rejected.status == 400
    assert rejected.body == {"error": "limit must be a positive integer"}
    assert client.request("GET", "/api/users").body == users
    assert client.request("GET", "/api/health").body == health

    second = client.request(
        "POST", "/api/users", {"name": "Dana", "email": "dana@example.com"}
    )
    assert second.status == 201
    assert second.body["id"] == health["next_user_id"]
    assert client.request("GET", "/api/users").body == users + [second.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "email",
    [
        pytest.param(" CARLA@example.com ", id="surrounding-spaces"),
        pytest.param("\tCARLA@example.com\r\n", id="surrounding-tabs-and-newlines"),
        pytest.param("\u00a0CARLA@example.com\u2003", id="surrounding-unicode-whitespace"),
    ],
)
def test_create_user_and_read_back(base_url: str, email: str) -> None:
    client = ApiClient(base_url)
    created = client.request("POST", "/api/users", {
        "name": " Carla ",
        "email": email,
    })
    assert created.status == 201
    assert created.body == {"id": 3, "name": "Carla", "email": "carla@example.com"}
    assert client.request("GET", "/api/users/3").body == created.body


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    ("name", "expected_name"),
    [
        pytest.param(" \tCarla Smith\r\n", "Carla Smith", id="ascii-edge-whitespace"),
        pytest.param(
            "\u00a0Carla\u2003Smith\u00a0", "Carla\u2003Smith", id="unicode-edge-whitespace"
        ),
    ],
)
def test_valid_user_name_normalization_preserves_internal_content(
    base_url: str, name: str, expected_name: str
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body

    created = client.request("POST", "/api/users", {"name": name, "email": "carla@example.com"})
    expected_user = {"id": 3, "name": expected_name, "email": "carla@example.com"}
    assert created.status == 201
    assert created.body == expected_user
    assert client.request("GET", "/api/users/3").body == expected_user
    assert client.request("GET", "/api/users").body == original_users + [expected_user]


@pytest.mark.api
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"name": "Carla"}, id="missing-email"),
        pytest.param({"name": "Carla", "email": " \t "}, id="blank-email"),
        pytest.param({"name": "Carla", "email": 42}, id="non-string-email"),
    ],
)
def test_invalid_create_is_rejected(base_url: str, payload: dict[str, object]) -> None:
    client = ApiClient(base_url)
    response = client.request("POST", "/api/users", payload)
    assert response.status == 400
    assert response.body == {"error": "name and email are required"}
    assert len(client.request("GET", "/api/users").body) == 2


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param("  ", id="spaces"),
        pytest.param("\t", id="tab"),
        pytest.param("\n", id="newline"),
        pytest.param(" \t\r\n ", id="mixed-whitespace"),
        pytest.param("\u00a0", id="nonbreaking-space"),
        pytest.param("\u2003\u00a0", id="mixed-unicode-whitespace"),
        pytest.param(None, id="null"),
        pytest.param(42, id="non-string"),
    ],
)
def test_invalid_user_name_does_not_change_users_or_consume_id(base_url: str, name: object) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body

    rejected = client.request("POST", "/api/users", {"name": name, "email": "casey@example.com"})
    assert rejected.status == 400
    assert rejected.body == {"error": "name and email are required"}
    assert client.request("GET", "/api/users").body == original_users

    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"}
    )
    assert created.status == 201
    assert created.body == {"id": 3, "name": "Casey", "email": "casey@example.com"}
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "email",
    [
        "carla.example.com",
        "@example.com",
        "carla@",
        pytest.param("car la@example.com", id="space-in-local-part"),
        pytest.param("carla@exam ple.com", id="space-in-domain"),
        pytest.param("car\tla@example.com", id="tab-in-local-part"),
        pytest.param("carla@exam\tple.com", id="tab-in-domain"),
        pytest.param("car\nla@example.com", id="newline-in-local-part"),
        pytest.param("carla@exam\nple.com", id="newline-in-domain"),
        pytest.param("car\u00a0la@example.com", id="unicode-space-in-local-part"),
        pytest.param("carla@exam\u2003ple.com", id="unicode-space-in-domain"),
    ],
)
def test_create_user_with_malformed_email_is_rejected(base_url: str, email: str) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body

    response = client.request("POST", "/api/users", {"name": "Carla", "email": email})
    assert response.status == 400
    assert response.body == {"error": "valid email is required"}
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health

    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body == {
        "id": original_health["next_user_id"],
        "name": "Carla",
        "email": "carla@example.com",
    }
    fetched = client.request("GET", f"/api/users/{created.body['id']}")
    assert fetched.status == 200
    assert fetched.body == created.body
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"", id="empty-body"),
        pytest.param(b'{"name": "Carla",', id="truncated-object"),
        pytest.param(
            b'{"name": "Carla", "email": "carla@example.com"} trailing',
            id="trailing-data",
        ),
        pytest.param(b"\xff", id="invalid-utf8"),
        pytest.param(b"[" * 10000 + b"0" + b"]" * 10000, id="excessive-nesting"),
        pytest.param(
            b'{"child":' * 10000 + b"0" + b"}" * 10000,
            id="excessive-object-nesting",
        ),
    ],
)
def test_malformed_json_preserves_state_and_allows_valid_creation(
    base_url: str, body: bytes
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    original_health = client.request("GET", "/api/health").body
    request = Request(
        f"{base_url}/api/users",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )

    with pytest.raises(HTTPError) as error:
        urlopen(request, timeout=5)
    with error.value as response:
        response_body = response.read()
        assert response.status == 400
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(response_body))
        assert json.loads(response_body) == {"error": "Invalid JSON"}
    assert client.request("GET", "/api/users").body == original_users
    assert client.request("GET", "/api/health").body == original_health

    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body == {
        "id": original_health["next_user_id"],
        "name": "Carla",
        "email": "carla@example.com",
    }
    fetched = client.request("GET", f"/api/users/{created.body['id']}")
    assert fetched.status == 200
    assert fetched.body == created.body
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
def test_create_user_with_existing_normalized_email_is_rejected(base_url: str) -> None:
    client = ApiClient(base_url)
    response = client.request("POST", "/api/users", {
        "name": "Another Anna",
        "email": " ANNA@example.com ",
    })
    assert response.status == 409
    assert response.body == {"error": "email already exists"}
    assert len(client.request("GET", "/api/users").body) == 2


@pytest.mark.api
@pytest.mark.contract
def test_duplicate_of_new_user_does_not_consume_next_id(base_url: str) -> None:
    client = ApiClient(base_url)
    first = client.request(
        "POST", "/api/users", {"name": "Carla", "email": " CARLA@example.com "}
    )
    assert first.status == 201
    assert first.body == {"id": 3, "name": "Carla", "email": "carla@example.com"}

    rejected = client.request(
        "POST", "/api/users", {"name": "Another Carla", "email": "carla@EXAMPLE.com"}
    )
    assert rejected.status == 409
    assert rejected.body == {"error": "email already exists"}
    assert client.request("GET", "/api/users").body == [
        {"id": 1, "name": "Anna Smith", "email": "anna@example.com"},
        {"id": 2, "name": "Brian Miller", "email": "brian@example.com"},
        first.body,
    ]
    assert client.request("GET", "/api/health").body == {
        "status": "ok", "user_count": 3, "next_user_id": 4,
    }

    next_user = client.request(
        "POST", "/api/users", {"name": "Dana", "email": "dana@example.com"}
    )
    assert next_user.status == 201
    assert next_user.body["id"] == 4


@pytest.mark.api
def test_unknown_route_returns_404(base_url: str) -> None:
    response = ApiClient(base_url).request("GET", "/api/unknown")
    assert response.status == 404


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/api/users", id="collection"),
        pytest.param("/api/users?limit=1", id="collection-query"),
    ],
)
def test_users_options_returns_supported_methods(base_url: str, path: str) -> None:
    request = Request(f"{base_url}{path}", method="OPTIONS")
    with urlopen(request, timeout=5) as response:
        assert response.status == 204
        assert response.headers["Allow"] == "GET, POST, OPTIONS"
        assert response.headers["Content-Length"] == "0"
        assert response.read() == b""


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("body", [b"", b'{"name":'])
def test_users_options_preserves_user_state(base_url: str, body: bytes) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    request = Request(
        f"{base_url}/api/users",
        data=body,
        method="OPTIONS",
        headers={"Content-Type": "application/json"},
    )

    with urlopen(request, timeout=5) as response:
        assert response.status == 204
        assert response.read() == b""

    assert client.request("GET", "/api/users").body == original_users
    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == 3
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
def test_users_options_after_creation_keeps_discovery_and_next_id(base_url: str) -> None:
    client = ApiClient(base_url)
    first = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert first.status == 201
    assert first.body["id"] == 3

    request = Request(f"{base_url}/api/users?limit=1", method="OPTIONS")
    with urlopen(request, timeout=5) as response:
        assert response.status == 204
        assert response.headers["Allow"] == "GET, POST, OPTIONS"
        assert response.headers["Content-Length"] == "0"
        assert response.read() == b""

    assert client.request("GET", "/api/users/3").body == first.body
    second = client.request(
        "POST", "/api/users", {"name": "Dana", "email": "dana@example.com"}
    )
    assert second.status == 201
    assert second.body["id"] == 4
    assert client.request("GET", "/api/users").body == [
        {"id": 1, "name": "Anna Smith", "email": "anna@example.com"},
        {"id": 2, "name": "Brian Miller", "email": "brian@example.com"},
        first.body,
        second.body,
    ]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/api/users/1", id="existing-user"),
        pytest.param("/api/users/999", id="missing-user"),
        pytest.param("/api/unknown", id="unknown-route"),
    ],
)
def test_options_on_other_routes_returns_404_without_changing_users(
    base_url: str, path: str
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    request = Request(
        f"{base_url}{path}",
        data=b'{"name":',
        method="OPTIONS",
        headers={"Content-Type": "application/json"},
    )

    with pytest.raises(HTTPError) as error:
        urlopen(request, timeout=5)
    with error.value as response:
        response_body = response.read()
        assert response.status == 404
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(response_body))
        assert json.loads(response_body) == {"error": "Resource not found"}

    assert client.request("GET", "/api/users").body == original_users
    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body["id"] == 3


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/api/users", id="collection"),
        pytest.param("/api/users/1", id="existing-user"),
        pytest.param("/api/users/999", id="missing-user"),
        pytest.param("/api/users?limit=1", id="collection-query"),
    ],
)
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            b'{"name": "Carla", "email": "carla@example.com"}', id="valid-user"
        ),
        pytest.param(b'{"name":', id="malformed-json"),
    ],
)
def test_unsupported_user_method_returns_405(
    base_url: str, method: str, path: str, body: bytes
) -> None:
    client = ApiClient(base_url)
    original_users = client.request("GET", "/api/users").body
    request = Request(
        f"{base_url}{path}",
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(HTTPError) as error:
        urlopen(request, timeout=5)
    with error.value as response:
        response_body = response.read()
        assert response.status == 405
        assert response.headers["Allow"] == "GET, POST"
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(response_body))
        assert json.loads(response_body) == {"error": "Method not allowed"}

    assert client.request("GET", "/api/users").body == original_users
    created = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert created.status == 201
    assert created.body == {"id": 3, "name": "Carla", "email": "carla@example.com"}
    assert client.request("GET", "/api/users/3").body == created.body
    assert client.request("GET", "/api/users").body == original_users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/api/users", "/api/users/3", "/api/users/999"])
def test_unsupported_method_after_creation_preserves_users_and_next_id(
    base_url: str, method: str, path: str
) -> None:
    client = ApiClient(base_url)
    first = client.request(
        "POST", "/api/users", {"name": "Carla", "email": "carla@example.com"}
    )
    assert first.status == 201
    assert first.body["id"] == 3
    users_before = client.request("GET", "/api/users").body

    request = Request(
        f"{base_url}{path}",
        data=b'{"name": "Changed", "email": "changed@example.com"}',
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(HTTPError) as error:
        urlopen(request, timeout=5)
    with error.value as response:
        body = response.read()
        assert response.status == 405
        assert response.headers["Allow"] == "GET, POST"
        assert response.headers["Content-Length"] == str(len(body))
        assert json.loads(body) == {"error": "Method not allowed"}

    assert client.request("GET", "/api/users").body == users_before
    assert client.request("GET", "/api/users/3").body == first.body
    second = client.request(
        "POST", "/api/users", {"name": "Dana", "email": "dana@example.com"}
    )
    assert second.status == 201
    assert second.body["id"] == 4
    assert client.request("GET", "/api/users").body == users_before + [second.body]


@pytest.mark.api
@pytest.mark.contract
def test_utf8_json_user_round_trip_preserves_multibyte_text(base_url: str) -> None:
    client = ApiClient(base_url)
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body
    name = "  Анна 李 👩‍💻  "
    payload = json.dumps(
        {"name": name, "email": " MULTIBYTE@example.com "}, ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        f"{base_url}/api/users", data=payload, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    expected = {
        "id": health["next_user_id"], "name": name.strip(), "email": "multibyte@example.com",
    }

    with urlopen(request, timeout=5) as response:
        body = response.read()
        assert response.status == 201
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(body))
        assert json.loads(body) == expected

    assert client.request("GET", f"/api/users/{expected['id']}").body == expected
    assert client.request("GET", "/api/users").body == users + [expected]
    assert client.request("GET", "/api/health").body == {
        "status": "ok", "user_count": health["user_count"] + 1,
        "next_user_id": health["next_user_id"] + 1,
    }


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["GET", "POST", "OPTIONS"])
def test_malformed_request_url_returns_json_without_changing_users(
    base_url: str, method: str,
) -> None:
    client = ApiClient(base_url)
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        connection.connect()
        assert connection.sock is not None
        connection.sock.sendall(
            (f"{method} http://[::1/api/users HTTP/1.0\r\n"
             "Host: localhost\r\nContent-Length: 0\r\n\r\n").encode("ascii")
        )
        response = HTTPResponse(connection.sock)
        response.begin()
        body = response.read()
        assert response.status == 400
        assert response.headers.get_content_type() == "application/json"
        assert response.headers.get_content_charset() == "utf-8"
        assert response.headers["Content-Length"] == str(len(body))
        assert json.loads(body) == {"error": "Invalid request URL"}
    finally:
        connection.close()

    assert client.request("GET", "/api/users").body == users
    assert client.request("GET", "/api/health").body == health
    created = client.request(
        "POST", "/api/users", {"name": "Casey", "email": "casey@example.com"},
    )
    assert created.status == 201
    assert created.body["id"] == health["next_user_id"]
    assert client.request("GET", "/api/users").body == users + [created.body]


@pytest.mark.api
@pytest.mark.contract
@pytest.mark.parametrize("method", ["GET", "POST", "OPTIONS"])
def test_valid_absolute_request_url_preserves_routing_contract(
    base_url: str, method: str,
) -> None:
    client = ApiClient(base_url)
    users = client.request("GET", "/api/users").body
    health = client.request("GET", "/api/health").body
    created = {"id": health["next_user_id"], "name": "Casey", "email": "casey@example.com"}
    payload = json.dumps({"name": " Casey ", "email": " CASEY@example.com "}).encode("utf-8")
    connection = HTTPConnection(base_url.removeprefix("http://"), timeout=5)
    try:
        connection.request(
            method, f"{base_url}/api/users?limit=1",
            body=payload if method == "POST" else None,
            headers={"Content-Type": "application/json"} if method == "POST" else {},
        )
        response = connection.getresponse()
        body = response.read()
        assert response.headers["Content-Length"] == str(len(body))
        if method == "OPTIONS":
            assert response.status == 204
            assert response.headers["Allow"] == "GET, POST, OPTIONS"
            assert body == b""
        else:
            assert response.status == (201 if method == "POST" else 200)
            assert response.headers.get_content_type() == "application/json"
            assert json.loads(body) == (created if method == "POST" else users[:1])
    finally:
        connection.close()

    expected_users = users + [created] if method == "POST" else users
    assert client.request("GET", "/api/users").body == expected_users
    assert client.request("GET", "/api/health").body == {
        "status": "ok", "user_count": len(expected_users),
        "next_user_id": health["next_user_id"] + int(method == "POST"),
    }
    if method == "POST":
        assert client.request("GET", f"/api/users/{created['id']}").body == created
