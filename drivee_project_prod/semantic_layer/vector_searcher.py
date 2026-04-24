from qdrant_client import QdrantClient

from qdrant_client import models


class VectorSearcher:

    """
        Класс, предназначенный для поиска по векторами и полезной нагрузке (payload)
        в векторном хранилище qdrant.

        client - экземпляр клиента к векторному хранилищу
        collection_name - название коллекции, к которой подключается клиент
    """

    def __init__(self, client: QdrantClient, collection_name: str):
        self.client = client
        self.collection_name = collection_name

    def _check_collection(self) -> bool:
        return self.client.collection_exists(collection_name=self.collection_name)

    def _search_by_type(self, query_vector: list, doc_type: str, limit: int = 5):
        """
            Метод принимает на вход эмбеддинг запроса, прошедшего через интент модель
            Ищет близкие векторы по типу данных, среди которых могут быть: метрики, определения колонок, примеры запросов, синонимы

            query_vector - векторное представление (эмбеддинг) нормализованного с помощью интент модели запроса от пользователя
            doc_type - тип документа, который хранится в метаданных векторов в векторном хранилище
            limit - топ подходящих векторов

        """
        search_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key='type',
                    match=models.MatchValue(value=doc_type)
                )
            ]
        )
        return self.client.query_points(
            collection_name=self.collection_name,
            query=query_vector,
            query_filter=search_filter,
            limit=limit
        )        

    def smart_search(self, query_vector: list):
        """
            Метод поиска по всем типам в векторной базе данных.
            Вызывает приватный метод _search_by_type для поиска по всем типам
            Возвращает словарь с подходящими векторами
        """
        if not self._check_collection():
            return None
        
        metrics = self._search_by_type(query_vector, 'metric', 2)
        columns = self._search_by_type(query_vector, 'column', 5)
        examples = self._search_by_type(query_vector, 'example', 2)
        aliases = self._search_by_type(query_vector, 'alias', 2)

        return {
            'metrics': metrics,
            'columns': columns,
            'examples': examples,
            'aliases': aliases
        }
    

if __name__ == '__main__':
    from sentence_transformers import SentenceTransformer
    client = QdrantClient('http://localhost:6333')
    searcher = VectorSearcher(client=client, collection_name='sql_ai_knowledge')

    model = SentenceTransformer('BAAI/bge-m3')
    quer = model.encode('Я хочу увдеть выручку за всё время по всем заказам').tolist()
    
    search_res = searcher.smart_search(quer)
    print(search_res)