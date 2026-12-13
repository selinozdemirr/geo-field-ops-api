# geo-field-ops-api

Sahadaki arıza, bakım ve iş emirlerini coğrafi olarak yöneten bir backend servisi. Saha cihazlarından gelen telemetriyi iş emirlerine dönüştürür, bu iş emirlerini doğru bölgeye ve doğru ekibe yönlendirir ve SLA süreleriyle takip eder.

**Teknolojiler:** FastAPI · async SQLAlchemy 2 · PostgreSQL + PostGIS · Alembic · Firebase Authentication · pytest

---

## 1. Problem

Geniş bir alana yayılmış saha altyapısında (boru hatları, vanalar, sensör düğümleri) arızalar iki kanaldan gelir:

- Saha cihazlarının gönderdiği telemetri
- Operatörlerin elle açtığı kayıtlar

Bu arızaların yönetiminde dört temel sorun var:

1. **Konumdan sorumluluğa geçiş:** Bir arıza koordinatının hangi bölgeye ve hangi sahibe ait olduğu belirlenmeli.
2. **Tekrarlayan sinyaller:** Aynı arızayı bildiren cihaz dakikada bir sinyal gönderebilir; ağ hataları nedeniyle istekler yeniden denenebilir. Bunların her biri yeni bir iş emri açmamalı.
3. **Önceliklendirme:** Açık vanalı bir boru patlaması ile düşük pil uyarısı aynı aciliyette değildir. Her iş emri bir öncelik puanı ve SLA süresi taşımalı.
4. **Yetki sınırları:** Operatör yalnızca kendi sahalarını görmeli. Teknisyen yalnızca kendi işini ve yakınındaki boş işleri görmeli. Durum geçişlerini yalnızca yetkili rol yapabilmeli.

## 2. Mimari

```mermaid
flowchart LR
    subgraph İstemciler
        D[Saha cihazı / gateway]
        O[Operatör]
        T[Teknisyen]
        A[Admin]
    end

    D & O & T & A -- "Bearer Firebase ID token" --> AUTH

    subgraph API["FastAPI (/api/v1)"]
        AUTH["security.py<br/>token → UID"] --> RBAC["deps.py<br/>UID → rol + saha erişimi"]
        RBAC --> R["Router'lar<br/>zones · work-orders · incidents · logs · users"]
        R --> TRI["triage.py<br/>önem · öncelik · SLA · durum geçişleri"]
        R --> SVC["services/work_orders.py<br/>bölge çözümleme · tekrarlara karşı güvenli açma"]
    end

    subgraph DB["PostgreSQL + PostGIS"]
        UR[(user_roles<br/>PK: firebase_uid)]
        Z[(zones<br/>geometry 4326 · GiST)]
        WO[(work_orders<br/>geography POINT · GiST<br/>partial unique index)]
        TL[(telemetry_logs<br/>geography POINT)]
    end

    RBAC --> UR
    SVC -- ST_Covers --> Z
    SVC -- "INSERT … ON CONFLICT" --> WO
    R -- ST_DWithin --> WO
    R --> TL
```

Mimarinin üç temel taşı var.

### Firebase UID ortak anahtar

- Kimliğin kaynağı Firebase Authentication'dır. Servis parola ya da oturum saklamaz; her istekte ID token'ı doğrular ve token'dan UID'yi çıkarır.
- Bu UID, veritabanında kişileri temsil eden tüm alanların ortak anahtarıdır:
  - `user_roles.firebase_uid` (PK)
  - `zones.owner_uid`
  - `work_orders.reported_by_uid`
  - `work_orders.assigned_tech_uid` (FK)
- Yetkilendirme kararları bu anahtarla tek sorguda verilir; harici bir kullanıcı servisine gerek kalmaz.
- Yerel geliştirmede Firebase kimlik dosyası yoksa UID, `X-Dev-User-Uid` header'ından alınır. `ENV=production` iken bu yol kapalıdır ve kimlik dosyası yoksa uygulama başlamaz.

### Geography/geometry katmanı

Her tablo, yaptığı işe uygun PostGIS tipini kullanır:

| Tablo.sütun | Tip | Neden |
|---|---|---|
| `zones.geometry` | `geometry(GEOMETRY, 4326)` | Poligon kapsama testleri (`ST_Covers`) ve alan hesabı (`ST_Area`) düzlemsel geometride hızlı ve kesindir. Point, Polygon ve MultiPolygon kabul edilir. `ST_IsValid` CHECK constraint'i kendini kesen poligonları veritabanı seviyesinde reddeder. |
| `work_orders.location` | `geography(POINT, 4326)` | Yakınlık sorguları doğrudan **metre** cinsindendir. GiST indeksi dönüşüm yapılmadan kullanılır. |
| `telemetry_logs.location` | `geography(POINT, 4326)` | Ölçümün alındığı konum (isteğe bağlı). |

API sınırında tüm coğrafi veriler GeoJSON'dur (RFC 7946, `[boylam, enlem]`). Giriş Pydantic ile doğrulanır; çıkış `ST_AsGeoJSON` ile üretilir.

### Partial unique index ile tekrarlara karşı güvenlik

```sql
CREATE UNIQUE INDEX uq_work_orders_open_incident
    ON work_orders (external_site_id, hardware_node_id, incident_type)
    WHERE status IN ('OPEN', 'ASSIGNED', 'IN_PROGRESS');
```

- Aynı saha, cihaz ve arıza tipi için **en fazla bir açık iş emri** olabilir. İş emri RESOLVED ya da VERIFIED olduğunda kısıt kalkar; aynı arıza tekrarlarsa yeni iş emri açılabilir.
- Ingest akışı önce açık iş emrini arar, bulamazsa `INSERT … ON CONFLICT DO NOTHING` dener. Ekleme çakışırsa kazanan satırı tekrar okur.
- Kural uygulama kodunda değil veritabanındadır. Bu yüzden aynı anda gelen istekler ya da birden fazla API örneği bile ikinci bir iş emri açamaz.
- Kapsama `external_site_id` bilinçli olarak dahil edilmiştir. Farklı sahalar aynı cihaz kimliğini kullansa bile bir saha diğerinin iş emrini göremez.

## 3. Temel özellikler

### Coğrafi bölge çözümleme (`ST_Covers`)

`zone_id` verilmeden açılan her iş emri, aynı sahadaki bölgeler arasında noktayı kapsayan **en küçük** bölgeye bağlanır:

```sql
SELECT id FROM zones
WHERE external_site_id = :site AND ST_Covers(geometry, :point)
ORDER BY ST_Area(geometry) LIMIT 1;
```

- İç içe bölgelerde (örneğin bir parsel içindeki vana odası) en özel bölge seçilir.
- `ST_Covers` sınır üzerindeki noktaları da kapsar.
- Hiçbir bölge noktayı kapsamıyorsa `zone_id` boş kalır.

### Metre bazlı yakınlık araması (`ST_DWithin`)

```
GET /api/v1/work-orders?near_lon=29.0&near_lat=41.0&radius_m=500
```

- `geography` üzerinde çalışan `ST_DWithin` mesafeyi metre cinsinden ölçer ve GiST indeksini kullanır.
- Sonuçlar öncelik puanına göre azalan, ardından SLA süresine göre artan sırada döner.
- Durum, önem, bölge, olay tipi ve teknisyen filtreleriyle birleştirilebilir.
- Teknisyenler atanmamış OPEN işleri yalnızca bu sorguyla görebilir. Böylece sahadaki teknisyen yakınındaki boş işleri bulur, uzaktaki işleri görmez.

### Dinamik SLA ve triyaj

Kurallar `app/core/triage.py` içinde saf fonksiyonlar olarak tanımlıdır ve veritabanı olmadan test edilir.

| | Öncelik ağırlığı | SLA süresi |
|---|---|---|
| CRITICAL | 70 | 4 saat |
| HIGH | 50 | 24 saat |
| MEDIUM | 30 | 72 saat |
| LOW | 10 | 7 gün |

**Öncelik puanı (0–100)** = önem ağırlığı + olay tipi ağırlığı. Olay tipi ağırlıkları:

| PIPE_BURST | VALVE_STUCK | SENSOR_DRIFT | LOW_BATTERY | ROUTINE_MAINTENANCE |
|---|---|---|---|---|
| 30 | 20 | 10 | 5 | 0 |

Telemetriden otomatik açılan iş emirlerinde önem derecesi ölçümden türetilir:

| Olay | Koşul | Önem |
|---|---|---|
| PIPE_BURST | `valve_open = true` (su kaybı sürüyor) | **CRITICAL** → öncelik 100 |
| PIPE_BURST | vana kapalı veya bilinmiyor | HIGH |
| VALVE_STUCK | – | HIGH |
| LOW_BATTERY, SENSOR_DRIFT | – | MEDIUM |

### İş emri yaşam döngüsü

```
OPEN ──► ASSIGNED ──► IN_PROGRESS ──► RESOLVED ──► VERIFIED
  ▲          │                           │
  └──────────┘                           └──► IN_PROGRESS (yeniden açma)
```

- Yaşam döngüsünde tanımlı olmayan bir geçiş istenirse `409 Conflict` döner.
- Geçiş geçerli ama rol yetkili değilse `403 Forbidden` döner.
- RESOLVED'a geçişte `resolved_at` otomatik doldurulur.

### Rol bazlı erişim kontrolü

Bir operatörün **sahaları**, `owner_uid` değeri kendisi olan bir bölgesinin bulunduğu `external_site_id`'lerdir.
- Her sahanın tek bir sahibi vardır. Sahayı ilk bölgeyi oluşturan operatör sahiplenir.
- Aynı anda gelen sahiplenme istekleri advisory lock ile sıraya sokulur.

| Yetki | operator | technician | admin |
|---|---|---|---|
| Bölge oluşturma / görme | Kendi sahaları | – | Tümü; bir operatör adına da oluşturabilir |
| İş emri açma | Kendi sahaları | – | Tümü |
| İş emri görme | Kendi sahaları | Kendisine atananlar + yakınlık sorgusunda atanmamış OPEN işler | Tümü |
| Teknisyen atama | – | – | ✓ |
| Durum geçişi | RESOLVED → VERIFIED | Kendi işinde ASSIGNED → IN_PROGRESS → RESOLVED | Tüm geçerli geçişler |
| Telemetri ve arıza bildirimi | Kendi sahaları | – | Tümü |
| Kullanıcı rolleri | – | – | ✓ (kendi admin rolünü kaldıramaz) |

- Kimliği doğrulanmış ama rolü olmayan kullanıcılar `403` alır.
- Başka bir operatörün sahasına ait kayıtlara erişim denemeleri de `403` döner.

## 4. Veri modeli

| Tablo | Temel alanlar |
|---|---|
| `user_roles` | `firebase_uid` (PK), `email` (unique), `full_name`, `role` (operator · technician · admin) |
| `zones` | `id`, `external_site_id`, `owner_uid`, `name`, `geometry`, `metadata_json` (JSONB) |
| `work_orders` | `id`, `external_site_id`, `zone_id` (FK), `hardware_node_id`, `reported_by_uid`, `assigned_tech_uid` (FK), `incident_type`, `severity`, `status`, `location`, `priority_score`, `sla_deadline`, `created_at`, `resolved_at` |
| `telemetry_logs` | `id`, `external_site_id`, `hardware_node_id`, `event_type`, `moisture`, `battery_volts`, `rssi`, `valve_open`, `location`, `recorded_at` |

- Enum alanlar PostgreSQL'in native enum tipleriyle tutulur.
- Şema yalnızca Alembic migration'larıyla yönetilir.

## 5. Kurulum ve çalıştırma

Gereksinimler: Python 3.11+ ve PostgreSQL 16+ ile PostGIS 3.4+. Veritabanı için iki seçenek var.

### Seçenek A: Yerel PostgreSQL + PostGIS

```bash
createdb geo_field_ops
createdb geo_field_ops_test
psql -d geo_field_ops -c "SELECT postgis_full_version();"   # PostGIS kurulu mu?
```

`.env` dosyasında yerel bağlantıyı kullanın:

```bash
cp .env.example .env
# .env → DATABASE_URL=postgresql+asyncpg://<kullanıcı>@localhost:5432/geo_field_ops
```

### Seçenek B: Docker Compose

```bash
cp .env.example .env                 # varsayılan URL bu servise göre ayarlı
docker compose up -d db              # postgis/postgis:16-3.4; test veritabanını da oluşturur
# 5432 portu doluysa: POSTGRES_PORT=5433 docker compose up -d db  (ve .env'deki portu güncelleyin)
```

### Uygulamayı başlatma

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

alembic upgrade head                 # PostGIS eklentisi, tablolar, indeksler
uvicorn app.main:app --reload
```

- Sağlık kontrolü: `curl localhost:8000/health` → `{"status":"ok"}`
- Etkileşimli API dokümantasyonu: http://localhost:8000/docs
- Kontrol paneli: http://localhost:8000/ — harita, iş emri akışı ve rol bazlı aksiyonlar. Yalnızca production dışında açılır; kullanıcı seçici istekleri `X-Dev-User-Uid` header'ı ile gönderir.

### İlk admin kullanıcısını oluşturma

Roller API üzerinden yalnızca admin tarafından yönetilir. Bu yüzden ilk admin doğrudan veritabanına eklenir. `<firebase-uid>` yerine kullanıcının Firebase UID'sini yazın; yerel geliştirmede herhangi bir metin olabilir.

```bash
psql -d geo_field_ops -c "INSERT INTO user_roles (firebase_uid, email, full_name, role)
  VALUES ('<firebase-uid>', 'admin@example.com', 'Admin', 'admin');"
```

Sonraki kullanıcılar API ile eklenir:

```bash
curl -X PUT localhost:8000/api/v1/users/op-1 -H 'X-Dev-User-Uid: <firebase-uid>' \
  -H 'Content-Type: application/json' -d '{"role":"operator","email":"op@example.com"}'
```

### Demo verisi

Gaziantep'te iki bölge (`GZT-01` sahası), `admin-1`, `op-1` ve `tech-1` kullanıcıları ve farklı öncelik ve durumlarda altı iş emri yükler. Script tekrar çalıştırılabilir; demo sahası zaten varsa yeni kayıt eklemez.

```bash
python -m scripts.seed_demo
```

Ardından http://localhost:8000/ adresindeki kontrol panelinde kullanıcı seçiciyle roller arasında geçiş yapabilirsiniz.

### Testler

```bash
pytest                               # 21 birim testi; veritabanı gerektirmez

# Tüm paket (39 test), gerçek PostGIS üzerinde:
TEST_DATABASE_URL=postgresql+asyncpg://<kullanıcı>@localhost:5432/geo_field_ops_test pytest
```

- Entegrasyon testleri şunları kapsar:
  - PostGIS akışı (`ST_Covers`, `ST_DWithin`)
  - Rol ve saha izolasyonunun 403 senaryoları
  - Rol bazlı durum geçişleri
  - Ingest isteklerinin tekrarlara karşı güvenliği
  - Aynı anda gönderilen 8 isteğin tek iş emri üretmesi
- Her test şemayı migration'larla sıfırdan kurar (`downgrade base` → `upgrade head`). `TEST_DATABASE_URL`'ye yalnızca silinebilir bir test veritabanı verin.

## 6. Örnek istekler

Örneklerde yerel geliştirme kimliği (`X-Dev-User-Uid`) kullanılır. Production'da bunun yerine `Authorization: Bearer <Firebase ID token>` gönderilir.

**Operatör bir saha bölgesi tanımlar:**

```bash
curl -X POST localhost:8000/api/v1/zones -H 'X-Dev-User-Uid: op-1' -H 'Content-Type: application/json' -d '{
  "external_site_id": "SITE-1", "name": "Kuzey parseli",
  "geometry": {"type": "Polygon", "coordinates": [[[28.99,40.99],[29.01,40.99],[29.01,41.01],[28.99,41.01],[28.99,40.99]]]}
}'
```

**Cihaz arıza bildirir (`/incidents/ingest`):**

```bash
curl -i -X POST localhost:8000/api/v1/incidents/ingest -H 'X-Dev-User-Uid: op-1' -H 'Content-Type: application/json' -d '{
  "external_site_id": "SITE-1", "hardware_node_id": "N-1",
  "latitude": 41.0, "longitude": 29.0, "event_type": "PIPE_BURST",
  "moisture": 88.0, "battery_volts": 3.7, "rssi": -71, "valve_open": true
}'
```

İlk istekte iş emri açılır ve `201 Created` döner:

```json
{
  "telemetry_log_id": 1,
  "created": true,
  "work_order": {
    "id": "6f1c…", "zone_id": "a3e2…", "hardware_node_id": "N-1",
    "incident_type": "PIPE_BURST", "severity": "CRITICAL", "status": "OPEN",
    "priority_score": 100, "sla_deadline": "…(+4 saat)",
    "location": {"type": "Point", "coordinates": [29, 41]}
  }
}
```

Aynı istek tekrar gönderilirse (yeniden deneme ya da cihazın sonraki sinyali) ölçüm yine loglanır ama yeni iş emri açılmaz. Yanıt `200 OK` olur ve mevcut iş emri döner:

```json
{"telemetry_log_id": 2, "created": false, "work_order": {"id": "6f1c…", "status": "OPEN", "…": "…"}}
```

`event_type` bir arıza değilse (örneğin `"reading"`) yalnızca telemetri kaydedilir ve yanıt `{"created": false, "work_order": null}` olur.

**Admin teknisyen atar, teknisyen işi ilerletir:**

```bash
curl -X PATCH localhost:8000/api/v1/work-orders/<id> -H 'X-Dev-User-Uid: <admin-uid>' \
  -H 'Content-Type: application/json' -d '{"assigned_tech_uid": "tech-1"}'      # → ASSIGNED
curl -X PATCH localhost:8000/api/v1/work-orders/<id> -H 'X-Dev-User-Uid: tech-1' \
  -H 'Content-Type: application/json' -d '{"status": "IN_PROGRESS"}'
```

**Teknisyen yakınındaki işleri arar (`ST_DWithin`, 500 m):**

```bash
curl "localhost:8000/api/v1/work-orders?near_lon=29.0&near_lat=41.0&radius_m=500" -H 'X-Dev-User-Uid: tech-1'
```

Yanıt, teknisyene atanmış işlerle 500 m içindeki atanmamış OPEN işleri içerir ve öncelik sırasıyla döner.

## 7. Proje yapısı

```
app/
  main.py                  FastAPI uygulaması, /health, CORS, /api/v1, kontrol paneli (/)
  web/index.html           Tek sayfalık kontrol paneli (harita + iş emri akışı)
  core/config.py           .env tabanlı ayarlar (pydantic-settings)
  core/security.py         Firebase ID token doğrulama, yerel geliştirme kimliği
  core/triage.py           Önem, öncelik, SLA, durum ve rol geçiş kuralları
  api/deps.py              Rol çözümleme ve saha erişim kontrolleri
  api/v1/                  users · zones · work_orders · incidents · logs
  services/work_orders.py  Bölge çözümleme, tekrarlara karşı güvenli iş emri açma
  models/  schemas/        SQLAlchemy modelleri, Pydantic v2 şemaları (GeoJSON)
  db/session.py            Async engine ve session dependency
migrations/                Alembic (async); 0001 şema, 0002 tekrar önleme indeksi
scripts/seed_demo.py       Demo verisi (Gaziantep)
tests/                     Birim testleri; tests/integration → PostGIS gerektirir
```

**Migration iş akışı:**

```bash
alembic revision --autogenerate -m "açıklama"
alembic upgrade head
alembic check                       # modeller ile migration'lar arasında fark var mı
```

`0002` migration'ı, aynı saha, cihaz ve arıza tipi için birden fazla açık iş emri bulunan bir veritabanında başarısız olur. Böyle bir durumda önce mükerrer kayıtları kapatın.
