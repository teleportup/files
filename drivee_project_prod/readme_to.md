Прежде всего - поднять qdrant в docker

sudo docker run -p 6333:6333 -p 6334:6334 -v $(pwd)/qdrant_storage:/qdrant/storage:z qdrant/qdrant -d

Возможно, под винду другая команда

Далее выполнить Untitled.ipynb для каждого списка _payload, это позволит заполнить БД нужными векторами

Поднять redis тоже в докере

sudo docker run -p 6379:6379 -d --name llm_queue redis

Вроде всё по заготовкам

для теста - запустить main.py (написан гпт)

Комментари написаны в файлах semantic_layer