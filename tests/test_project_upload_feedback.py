import asyncio
import io

from fastapi import UploadFile
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app import main
from app.db import Base, Project, ProjectFile


def _session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return Session(engine)


def test_duplicate_proposal_error_is_rendered_in_upload_form(monkeypatch):
    db = _session()
    project = Project(id="project-upload", title="Proyecto de prueba")
    db.add_all(
        [
            project,
            ProjectFile(
                id="existing-proposal",
                project_id=project.id,
                original_name="oferta.pdf",
                relative_path="uploads/existing-proposal.pdf.enc",
                kind="propuesta",
            ),
        ]
    )
    db.commit()
    monkeypatch.setattr(main, "_user", lambda _request: {"username": "cargador", "role": "Carga"})

    post_request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    response = asyncio.run(
        main.upload_project_files(
            post_request,
            project.id,
            UploadFile(filename="proyecto.pdf", file=io.BytesIO(b"pdf")),
            [
                UploadFile(filename="oferta.pdf", file=io.BytesIO(b"pdf")),
                UploadFile(filename="oferta-2.pdf", file=io.BytesIO(b"pdf")),
                UploadFile(filename="oferta-3.pdf", file=io.BytesIO(b"pdf")),
            ],
            db,
        )
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("tab=recepcion&upload_error=duplicate_proposal")

    get_request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": f"/project/{project.id}",
            "query_string": b"tab=recepcion&upload_error=duplicate_proposal",
            "headers": [],
        }
    )
    page = main.project_page(get_request, project.id, "recepcion", db, "duplicate_proposal")

    assert main.DUPLICATE_PROPOSAL_ERROR.encode() in page.body
    assert b'<form method="post" enctype="multipart/form-data"' in page.body
    db.close()
