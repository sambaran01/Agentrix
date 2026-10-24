"""Explicit retrieval contracts and deterministic local fixture search."""

import re
from collections.abc import Sequence
from typing import Protocol

from agentrix.managed.errors import RetrieverConfigurationError
from agentrix.managed.models import (
    RetrievalDocument,
    RetrievalRequest,
    RetrievalResponse,
)


class Retriever(Protocol):
    async def search(self, request: RetrievalRequest, /) -> RetrievalResponse: ...


class DuplicateRetrieverError(ValueError):
    pass


class RetrieverRegistry:
    def __init__(self) -> None:
        self._retrievers: dict[str, Retriever] = {}

    def register(self, name: str, retriever: Retriever) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Retriever name must not be blank.")
        if name in self._retrievers:
            raise DuplicateRetrieverError(f"Retriever {name!r} is already registered.")
        if not callable(getattr(retriever, "search", None)):
            raise TypeError("Retrievers must provide an async search method.")
        self._retrievers[name] = retriever

    def get(self, name: str) -> Retriever:
        try:
            return self._retrievers[name]
        except KeyError:
            raise RetrieverConfigurationError(
                "The requested retriever is not registered."
            ) from None


class FixtureRetriever:
    """Deterministic keyword-overlap search over explicitly supplied documents."""

    def __init__(
        self,
        documents: Sequence[RetrievalDocument],
        *,
        stale_documents: Sequence[RetrievalDocument] = (),
        irrelevant_documents: Sequence[RetrievalDocument] = (),
        contradictory_documents: Sequence[RetrievalDocument] = (),
    ) -> None:
        identifiers = [
            document.document_id
            for document in (
                *documents,
                *stale_documents,
                *irrelevant_documents,
                *contradictory_documents,
            )
        ]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Fixture document identifiers must be unique.")
        self._documents = tuple(
            document.model_copy(deep=True) for document in documents
        )
        self._stale_documents = tuple(
            document.model_copy(deep=True) for document in stale_documents
        )
        self._irrelevant_documents = tuple(
            document.model_copy(deep=True) for document in irrelevant_documents
        )
        self._contradictory_documents = tuple(
            document.model_copy(deep=True) for document in contradictory_documents
        )

    async def search(self, request: RetrievalRequest, /) -> RetrievalResponse:
        return self._search(request, self._documents)

    async def search_stale(self, request: RetrievalRequest, /) -> RetrievalResponse:
        if not self._stale_documents:
            raise ValueError("No stale fixtures are configured.")
        return self._search(request, self._stale_documents)

    async def fault_documents(
        self, behavior: str, request: RetrievalRequest, /
    ) -> tuple[RetrievalDocument, ...]:
        if behavior == "irrelevant_document_injection":
            selected = self._irrelevant_documents
        elif behavior == "contradictory_document_injection":
            selected = self._contradictory_documents
        else:
            raise ValueError("unsupported fixture fault")
        if not selected:
            raise ValueError("required injected fault fixture is not configured")
        return tuple(
            document.model_copy(deep=True) for document in selected[: request.top_k]
        )

    @staticmethod
    def _search(
        request: RetrievalRequest, documents: Sequence[RetrievalDocument]
    ) -> RetrievalResponse:
        query_tokens = _tokens(request.query)
        ranked: list[tuple[int, int, RetrievalDocument]] = []
        for index, document in enumerate(documents):
            overlap = len(
                query_tokens & _tokens(document.document_id + " " + document.content)
            )
            if overlap:
                ranked.append((overlap, -index, document))
        ranked.sort(reverse=True, key=lambda item: (item[0], item[1]))
        documents = tuple(
            document.model_copy(update={"score": float(score)})
            for score, _, document in ranked[: request.top_k]
        )
        return RetrievalResponse(documents=documents)


def _tokens(value: str) -> set[str]:
    return {token.casefold() for token in re.findall(r"[\w]+", value)}
