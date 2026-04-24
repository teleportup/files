from redis import Redis
from sentence_transformers import SentenceTransformer
from qdrant_client import QdrantClient

from conversation.conversation_manager import ConversationManager
from semantic_layer.llm_client import LLMClient
from semantic_layer.vector_searcher import VectorSearcher
from semantic_layer.semantic_layer import SemanticLayer


def main():
    # Redis
    redis_client = Redis(
        host="localhost",
        port=6379,
        decode_responses=True
    )

    # Conversation manager
    conversation_manager = ConversationManager(redis_client)

    # LLM
    llm_client = LLMClient(
        model_name="openai/gpt-4o-mini"
    )

    # Embedder
    embedder = SentenceTransformer('BAAI/bge-m3')

    # Qdrant
    qdrant_client = QdrantClient(
        host="localhost",
        port=6333
    )

    vector_searcher = VectorSearcher(
        client=qdrant_client,
        collection_name="sql_ai_knowledge"
    )

    # Semantic layer
    semantic_layer = SemanticLayer(
        llm_client=llm_client,
        embedder=embedder,
        vector_searcher=vector_searcher,
        conversation_manager=conversation_manager
    )

    # interactive loop
    user_id = "debug_user3"

    while True:
        user_query = input("User: ")

        if user_query.lower() in ["exit", "quit"]:
            break

        result = semantic_layer.process(
            user_id=user_id,
            user_query=user_query
        )

        print("\nRESULT:")
        print(result)
        print()


if __name__ == "__main__":
    main()