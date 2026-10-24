"""Run-scoped LangChain retriever adapter for Agentrix-managed search."""

import importlib
from typing import Any, cast

from pydantic import ConfigDict, Field

from agentrix.adapters.context import ExecutionContext
from agentrix.managed.models import RetrievalRequest


class LangChainRetrievalDependencyError(ImportError):
    """Raised when LangChain Core is not installed."""


def make_agentrix_langchain_retriever(
    context: ExecutionContext, name: str, *, top_k: int = 5
) -> Any:
    """Return an async-only LangChain retriever bound to one execution context."""
    if not isinstance(context, ExecutionContext):
        raise TypeError("context must be an Agentrix ExecutionContext")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("retriever name must not be blank")
    if type(top_k) is not int or not 1 <= top_k <= 100:
        raise ValueError("top_k must be between 1 and 100")
    try:
        BaseRetriever = cast(
            Any, importlib.import_module("langchain_core.retrievers").BaseRetriever
        )
        Document = importlib.import_module("langchain_core.documents").Document
    except (ImportError, AttributeError):
        raise LangChainRetrievalDependencyError(
            "LangChain retrieval integration requires `pip install "
            "'agentrix[langchain]'`."
        ) from None

    async def get_relevant_documents(
        retriever: Any, query: str, *, run_manager: Any
    ) -> list[Any]:
        del run_manager
        result = await retriever.execution_context.retrievers.search(
            retriever.retriever_name,
            RetrievalRequest(query=query, top_k=retriever.result_limit),
        )
        return [
            Document(
                page_content=document.content,
                metadata={
                    **document.metadata,
                    "agentrix_document_id": document.document_id,
                    "agentrix_version": document.version,
                },
            )
            for document in result.documents
        ]

    def reject_sync_search(
        retriever: Any, query: str, *, run_manager: Any
    ) -> list[Any]:
        del retriever, query, run_manager
        raise RuntimeError(
            "Agentrix-managed retrievers require async LangChain invocation; "
            "use `ainvoke` or `aget_relevant_documents`."
        )

    retriever_class = type(
        "AgentrixManagedRetriever",
        (cast(Any, BaseRetriever),),
        {
            "__module__": __name__,
            "__annotations__": {
                "execution_context": Any,
                "retriever_name": str,
                "result_limit": int,
            },
            "model_config": ConfigDict(arbitrary_types_allowed=True, extra="forbid"),
            "execution_context": Field(exclude=True),
            "_aget_relevant_documents": get_relevant_documents,
            "_get_relevant_documents": reject_sync_search,
        },
    )
    return cast(Any, retriever_class)(
        execution_context=context,
        retriever_name=name,
        result_limit=top_k,
    )
