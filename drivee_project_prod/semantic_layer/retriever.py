class Retriever:

    """
    Обертка над поисковиком для векторной БД
    """

    def __init__(self, embedder, vector_searcher):
        self.embedder = embedder
        self.vector_searcher = vector_searcher

    def retrieve(self, query: str):
        query_vector = self.embedder.encode(query).tolist()
        return self.vector_searcher.smart_search(query_vector)