DB_CONTEXT = """
Table: public.train
Columns: city_id int, offset_hours int, order_id text, tender_id text,
  user_id text, driver_id text, status_order text, status_tender text,
  order_timestamp timestamp (DEFAULT time field), tender_timestamp timestamp,
  driveraccept_timestamp timestamp, driverarrived_timestamp timestamp,
  driverstarttheride_timestamp timestamp, driverdone_timestamp timestamp,
  clientcancel_timestamp timestamp, drivercancel_timestamp timestamp,
  order_modified_local timestamp, cancel_before_accept_local timestamp,
  distance_in_meters int, duration_in_seconds int,
  price_order_local numeric, price_tender_local numeric, price_start_local numeric

Semantic mappings (natural language -> physical column):
- поездка / заказ / trip / order           -> order_id
- тендер / tender                          -> tender_id
- водитель / driver                        -> driver_id
- пользователь / клиент / user             -> user_id
- город / city                             -> city_id
- отмена клиентом / client cancel          -> clientcancel_timestamp IS NOT NULL
- отмена водителем / driver cancel         -> drivercancel_timestamp IS NOT NULL
- любая отмена / any cancel                -> (clientcancel_timestamp IS NOT NULL OR drivercancel_timestamp IS NOT NULL)
- начало поездки / ride started            -> driverstarttheride_timestamp IS NOT NULL
- завершение поездки / ride completed      -> driverdone_timestamp IS NOT NULL
- принятие заказа / driver accepted        -> driveraccept_timestamp IS NOT NULL
- прибытие водителя / driver arrived       -> driverarrived_timestamp IS NOT NULL
- время создания заказа / order time       -> order_timestamp
- расстояние / distance                    -> distance_in_meters
- длительность / duration                  -> duration_in_seconds
- стоимость / price / выручка / revenue    -> price_order_local

Rules:
- trips/orders  -> COUNT(DISTINCT order_id)
- tenders       -> COUNT(DISTINCT tender_id)
- Only public.train exists.

Query patterns:
-- Cancels breakdown by type (client vs driver):
SELECT city_id,
  COUNT(DISTINCT order_id) FILTER (WHERE clientcancel_timestamp IS NOT NULL) AS client_cancels,
  COUNT(DISTINCT order_id) FILTER (WHERE drivercancel_timestamp IS NOT NULL) AS driver_cancels,
  COUNT(DISTINCT order_id) AS total_trips,
  ROUND(
    (COUNT(DISTINCT order_id) FILTER (WHERE clientcancel_timestamp IS NOT NULL OR drivercancel_timestamp IS NOT NULL))::decimal
    / NULLIF(COUNT(DISTINCT order_id), 0) * 100, 2
  ) AS cancel_pct
FROM public.train
WHERE order_timestamp >= CURRENT_TIMESTAMP - INTERVAL '6 months'
GROUP BY city_id
HAVING COUNT(DISTINCT order_id) > 1000
ORDER BY cancel_pct DESC
LIMIT 10

-- Monthly trips trend:
SELECT month, trips FROM (
  SELECT date_trunc('month', order_timestamp) AS month, COUNT(DISTINCT order_id) AS trips
  FROM public.train
  WHERE order_timestamp >= CURRENT_TIMESTAMP - INTERVAL '2 years'
  GROUP BY 1
) sub ORDER BY month LIMIT 24

-- Average ride distance by city:
SELECT city_id, ROUND(AVG(distance_in_meters)::decimal / 1000, 2) AS avg_km,
  COUNT(DISTINCT order_id) AS trips
FROM public.train
WHERE driverdone_timestamp IS NOT NULL
GROUP BY city_id
ORDER BY avg_km DESC
LIMIT 50
""".strip()