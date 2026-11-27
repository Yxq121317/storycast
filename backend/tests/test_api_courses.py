"""Course / book CRUD contract tests (the shared dataset every pipeline hangs off)."""

from __future__ import annotations


def test_course_crud_and_book_lifecycle(client, course, book):
    assert course["title"] == "测试课程·小种子"
    assert course["book_count"] == 0

    updated = client.put(f"/api/courses/{course['id']}", json={"summary": "更新后的简介"}).json()
    assert updated["summary"] == "更新后的简介"

    books = client.get(f"/api/courses/{course['id']}/books").json()
    assert [item["id"] for item in books] == [book["id"]]

    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["title"] == "小种子的春天"
    assert detail["status"] == "draft"
    assert detail["pages"] == []
    assert detail["characters"] == []
    assert detail["memory"] is None

    book_update = client.put(f"/api/books/{book['id']}", json={"synopsis": "春天来了"}).json()
    assert book_update["synopsis"] == "春天来了"

    assert client.delete(f"/api/books/{book['id']}").status_code == 204
    assert client.get(f"/api/books/{book['id']}").status_code == 404
    assert client.delete(f"/api/courses/{course['id']}").status_code == 204
    assert client.get(f"/api/courses/{course['id']}").status_code == 404


def test_missing_resources_return_404(client):
    assert client.get("/api/courses/nope").status_code == 404
    assert client.get("/api/books/nope").status_code == 404
    assert client.post("/api/courses/nope/books", json={}).status_code == 404


def test_upload_rejects_non_image(client):
    response = client.post(
        "/api/uploads",
        files={"file": ("notes.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 400
