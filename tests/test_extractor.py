from types import SimpleNamespace

from PIL import Image
from google.genai.errors import ClientError, ServerError
from openpyxl import Workbook

from agent.extractor import extract_proposal
from agent.schemas import Evidencia, Item, PropuestaExtraida, TotalesDeclarados
from agent.status import EstadoDocumento


def test_image_extraction_uses_gemini_json_schema(tmp_path, monkeypatch):
    path = tmp_path / "oferta.png"
    Image.new("RGB", (10, 10), "white").save(path)
    expected = PropuestaExtraida(
        archivo=path.name,
        fuente="image",
        proveedor="Proveedor de prueba",
        items=[
            Item(
                descripcion="Laptop",
                cantidad=1,
                precio_unitario=100,
                subtotal=100,
                evidencia=Evidencia(archivo=path.name, pagina=1, confianza=0.9),
            )
        ],
        totales_declarados=TotalesDeclarados(subtotal=100, impuestos=16, total=116),
        moneda="USD",
        confianza_global=0.9,
    )

    class FakeClient:
        def __enter__(self):
            self.models = self
            return self

        def __exit__(self, *_args):
            return False

        def generate_content(self, **kwargs):
            assert kwargs["model"] == "gemini-3.8-flash"
            assert kwargs["config"].response_json_schema == PropuestaExtraida.model_json_schema()
            return SimpleNamespace(text=expected.model_dump_json())

    monkeypatch.setattr("agent.extractor.genai.Client", lambda **_kwargs: FakeClient())
    proposal = extract_proposal(str(path), api_key="test-key")

    assert proposal.proveedor == "Proveedor de prueba"
    assert proposal.totales_declarados.total == 116


def test_xlsx_extraction_closes_workbook_and_does_not_invent_rows(tmp_path):
    path = tmp_path / "oferta.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Descripción", "Cantidad", "Unidad", "Precio unitario", "Subtotal"])
    sheet.append(["Equipo con datos", 1, "unidad", 125, 125])
    workbook.save(path)

    proposal = extract_proposal(str(path))

    assert len(proposal.items) == 1
    assert proposal.items[0].subtotal == 125
    assert proposal.totales_declarados.subtotal is None
    path.unlink()
    assert not path.exists()


def test_gemini_503_marks_proposal_retryable(tmp_path, monkeypatch):
    path = tmp_path / "oferta.png"
    Image.new("RGB", (10, 10), "white").save(path)
    calls = []

    class FakeClient:
        def __enter__(self):
            self.models = self
            return self

        def __exit__(self, *_args):
            return False

        def generate_content(self, **kwargs):
            calls.append(kwargs["model"])
            raise ServerError(503, {"error": {"status": "UNAVAILABLE"}})

    monkeypatch.setattr("agent.extractor.genai.Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr("agent.extractor.time.sleep", lambda _delay: None)

    proposal = extract_proposal(str(path), api_key="test-key")

    assert len(calls) == 4
    assert calls[-1] == "models/gemini-3.5-flash-lite"
    assert proposal._estado_evaluacion == EstadoDocumento.ERROR_API_503
    assert proposal.anomalias_ingesta


def test_gemini_quota_error_uses_lighter_model(tmp_path, monkeypatch):
    path = tmp_path / "oferta.png"
    Image.new("RGB", (10, 10), "white").save(path)
    expected = PropuestaExtraida(
        archivo=path.name,
        fuente="image",
        proveedor="Proveedor alternativo",
    )
    model_calls = []

    class FakeClient:
        def __enter__(self):
            self.models = self
            return self

        def __exit__(self, *_args):
            return False

        def generate_content(self, **kwargs):
            model_calls.append(kwargs["model"])
            if kwargs["model"] == "gemini-3.8-flash":
                raise ServerError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})
            return SimpleNamespace(text=expected.model_dump_json())

    monkeypatch.setattr("agent.extractor.genai.Client", lambda **_kwargs: FakeClient())

    proposal = extract_proposal(str(path), api_key="test-key")

    assert model_calls == ["gemini-3.8-flash", "models/gemini-3.5-flash-lite"]
    assert proposal.proveedor == "Proveedor alternativo"
    assert proposal._estado_evaluacion is None
    assert any("modelo alternativo" in warning for warning in proposal._advertencias_extraccion)


def test_gemini_quota_error_on_fallback_marks_document_retryable(tmp_path, monkeypatch):
    path = tmp_path / "oferta.png"
    Image.new("RGB", (10, 10), "white").save(path)
    model_calls = []

    class FakeClient:
        def __enter__(self):
            self.models = self
            return self

        def __exit__(self, *_args):
            return False

        def generate_content(self, **kwargs):
            model_calls.append(kwargs["model"])
            raise ServerError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}})

    monkeypatch.setattr("agent.extractor.genai.Client", lambda **_kwargs: FakeClient())

    proposal = extract_proposal(str(path), api_key="test-key")

    assert model_calls == ["gemini-3.8-flash", "models/gemini-3.5-flash-lite"]
    assert proposal._estado_evaluacion == EstadoDocumento.ERROR_API_429
    assert "429" in proposal.anomalias_ingesta[0]


def test_non_503_gemini_error_marks_proposal_unverified_without_retry(tmp_path, monkeypatch):
    path = tmp_path / "oferta.png"
    Image.new("RGB", (10, 10), "white").save(path)
    calls = []

    class FakeClient:
        def __enter__(self):
            self.models = self
            return self

        def __exit__(self, *_args):
            return False

        def generate_content(self, **_kwargs):
            calls.append("called")
            raise ClientError(401, {"error": {"status": "UNAUTHENTICATED"}})

    monkeypatch.setattr("agent.extractor.genai.Client", lambda **_kwargs: FakeClient())

    proposal = extract_proposal(str(path), api_key="test-key")

    assert len(calls) == 1
    assert proposal._estado_evaluacion == EstadoDocumento.NO_VERIFICADO
