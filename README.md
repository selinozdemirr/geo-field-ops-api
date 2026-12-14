# geo-field-ops-api

Sahadaki arıza, bakım ve iş emirlerini coğrafi olarak yöneten bağımsız bir backend mikroservisi. Saha cihazlarından gelen telemetriyi iş emirlerine dönüştürür, bu iş emirlerini doğru bölgeye ve doğru ekibe yönlendirir ve SLA süreleriyle takip eder.

Akıllı sulama ve hassas tarım sistemlerine bir HTTP API olarak eklenir: parsellerin ürün, toprak ve nem eşiklerini bilir; sensör ölçümlerinden sulama arızasını ve aşırı sulamayı kendisi tespit eder; bağlantısı kesik kalan sahalardan biriken ölçümleri toplu ve tekrar gönderime dayanıklı biçimde alır.

![Saha Operasyon Paneli](docs/dashboard.png)

**Teknolojiler:** FastAPI · async SQLAlchemy 2 · PostgreSQL + PostGIS · Alembic · Firebase Authentication · pytest · Ruff · Docker · GitHub Actions

---

## 1. Problem

Geniş bir alana yayılmış saha altyapısında (boru hatları, vanalar, sensör düğümleri) arızalar iki kanaldan gelir:

- Saha cihazlarının gönderdiği telemetri
- Operatörlerin elle açtığı kayıtlar

Bu arızaların yönetiminde beş temel sorun var:

1. **Konumdan sorumluluğa geçiş:** Bir arıza koordinatının hangi bölgeye ve hangi sahibe ait olduğu belirlenmeli.
2. **Tekrarlayan sinyaller:** Aynı arızayı bildiren cihaz dakikada bir sinyal gönderebilir; ağ hataları nedeniyle istekler yeniden denenebilir. Bunların her biri yeni bir iş emri açmamalı.
3. **Önceliklendirme:** Açık vanalı bir boru patlaması ile düşük pil uyarısı aynı aciliyette değildir. Her iş emri bir öncelik puanı ve SLA süresi taşımalı.
4. **Yetki sınırları:** Operatör yalnızca kendi sahalarını görmeli. Teknisyen yalnızca kendi işini ve yakınındaki boş işleri görmeli. Durum geçişlerini yalnızca yetkili rol yapabilmeli. Saha cihazı ise bir kullanıcı hesabı olmadan, yalnızca kendi adına bildirim yapabilmeli.
5. **İzlenebilirlik:** Bir iş emrini kimin, ne zaman atadığı, ilerlettiği ve kapattığı sonradan görülebilmeli; SLA'sı aşılan işler anında fark edilmeli.

## 2. Mimari

```mermaid
flowchart LR
    subgraph İstemciler
        D[Saha cihazı / gateway]
        O[Operatör]
        T[Teknisyen]
        A[Admin]
    end

    O & T & A -- "Bearer Firebase ID token" --> AUTH
    D -- "X-Device-Key" --> DEV

    subgraph API["FastAPI (/api/v1)"]
        AUTH["security.py<br/>token → UID"] --> RBAC["deps.py<br/>UID → rol + saha erişimi"]
        DEV["deps.py<br/>anahtar hash'i → saha + cihaz"]
        RBAC --> R["Router'lar<br/>zones · work-orders · incidents · telemetry · logs · devices · users · stats"]
        DEV --> R
        R --> TRI["triage.py<br/>önem · öncelik · SLA · durum geçişleri"]
        R --> SVC["services/work_orders.py<br/>bölge çözümleme · tekrarlara karşı güvenli açma · geçmiş"]
    end

    subgraph DB["PostgreSQL + PostGIS"]
        UR[(user_roles<br/>PK: firebase_uid<br/>son konum: geography POINT)]
        Z[(zones<br/>geometry 4326 · GiST<br/>nem eşikleri: JSONB + CHECK)]
        WO[(work_orders<br/>geography POINT · GiST<br/>partial unique index)]
        TL[(telemetry_logs<br/>geography POINT · zone_id<br/>unique: saha + cihaz + zaman)]
        DK[(device_keys<br/>SHA-256 hash)]
        EV[(work_order_events<br/>yalnızca ekleme)]
    end

    RBAC --> UR
    DEV --> DK
    SVC --> EV
    SVC -- ST_Covers --> Z
    SVC -- "INSERT … ON CONFLICT" --> WO
    R -- ST_DWithin --> WO
    R -- "ST_Distance (teknisyen konumu)" --> UR
    R --> TL
```

Mimarinin üç temel taşı var.

### Firebase UID ortak anahtar

- Kullanıcı kimliğinin kaynağı Firebase Authentication'dır. Servis parola ya da oturum saklamaz; her istekte ID token'ı doğrular ve token'dan UID'yi çıkarır. Saha cihazları ise ayrı bir API anahtarıyla doğrulanır (bkz. [Cihaz kimlik doğrulaması](#cihaz-kimlik-doğrulaması)).
- Bu UID, veritabanında kişileri temsil eden tüm alanların ortak anahtarıdır:
  - `user_roles.firebase_uid` (PK)
  - `zones.owner_uid`
  - `work_orders.reported_by_uid` (cihazın açtığı işlerde `device:<anahtar öneki>`)
  - `work_orders.assigned_tech_uid` (FK)
  - `work_order_events.actor_uid` (aynı kural)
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

| PIPE_BURST | OVER_IRRIGATION | VALVE_STUCK | IRRIGATION_FAILURE | SENSOR_DRIFT | LOW_BATTERY | ROUTINE_MAINTENANCE |
|---|---|---|---|---|---|---|
| 30 | 25 | 20 | 20 | 10 | 5 | 0 |

Telemetriden otomatik açılan iş emirlerinde önem derecesi ölçümden türetilir:

| Olay | Koşul | Önem |
|---|---|---|
| PIPE_BURST | `valve_open = true` (su kaybı sürüyor) | **CRITICAL** → öncelik 100 |
| PIPE_BURST | vana kapalı veya bilinmiyor | HIGH |
| VALVE_STUCK | – | HIGH |
| LOW_BATTERY, SENSOR_DRIFT | – | MEDIUM |
| Herhangi bir ölçüm (ör. `"reading"`) | `moisture > max_moisture` ve `valve_open = true` | OVER_IRRIGATION, **CRITICAL** → öncelik 95 |
| Herhangi bir ölçüm | `moisture < min_moisture` | IRRIGATION_FAILURE, HIGH → öncelik 70 |
| Herhangi bir ölçüm | `battery_volts < 3.3` | LOW_BATTERY, MEDIUM |

Bir ölçüm en fazla bir iş emri tetikler. Kurallar şu sırayla denenir ve ilk eşleşen kazanır:

1. `event_type` alanında bildirilen arıza
2. Aşırı sulama
3. Sulama arızası
4. Düşük pil

Her iş emri aynı tekrar önleme kuralına tabidir: aynı saha, cihaz ve arıza tipi için açık bir iş emri varsa yenisi açılmaz.

### Parsel eşikleriyle sulama triyajı

Her bölge `metadata_json` alanında tarım bilgisi taşıyabilir. Bilinen anahtarlar doğrulanır, diğer anahtarlar olduğu gibi saklanır:

| Anahtar | Tip | Anlamı |
|---|---|---|
| `crop_type` | metin (≤ 64) | Ürün, ör. `pistachio` |
| `soil_type` | metin (≤ 64) | Toprak tipi, ör. `clay-loam` |
| `min_moisture` | 0–100 (%) | Bunun altındaki toprak nemi sulama arızasıdır |
| `max_moisture` | 0–100 (%) | Vana açıkken bunun üstündeki nem aşırı sulamadır |

- **Eşleştirme:** Ingest, ölçümün konumunu kapsayan en küçük bölgeyi `ST_Covers` ile bulur ve o bölgenin eşiklerini kullanır. Eşik tanımlı değilse ya da ölçüm hiçbir bölgenin içinde değilse nem kontrolü yapılmaz.
- **Aşırı sulama yalnızca vana açıkken:** Vana kapalıyken (ör. yağmurdan sonra) yüksek nem iş emri açmaz.
- **Sınır değerler:** Eşik değerinin kendisi normal sayılır: `min_moisture = 25` iken 25 normaldir, 24,9 arızadır.
- **İki katmanlı doğrulama:** API, `min_moisture < max_moisture` ve 0–100 aralığını doğrular (`422`). Aynı kural veritabanında `ck_zones_moisture_thresholds` CHECK constraint'i olarak da vardır; API dışından yazılan geçersiz eşik reddedilir.
- **Güncelleme:** `PATCH /api/v1/zones/{id}` ile bölgenin adı ve metadata'sı güncellenir. `metadata_json` nesnenin tamamını değiştirir; korunacak anahtarlar da gönderilmelidir. Yeni eşikler bir sonraki ölçümden itibaren geçerlidir.

**Pil eşiği:** Cihaz `event_type` alanında arıza bildirmese bile, ölçülen pil gerilimi 3,3 V'un altındaysa sunucu kendisi bir LOW_BATTERY iş emri açar.
- Ölçüm aynı anda başka bir arıza da gösteriyorsa, iş emri o arıza için açılır. Düşük pil, cihazın başka arıza göstermeyen bir sonraki ölçümünde yakalanır.
- Eşik 3,3 V'un kendisini kapsamaz: tam 3,3 V'luk bir ölçüm yalnızca loglanır.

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
| Teknisyen atama ve en yakın teknisyen önerisi | – | – | ✓ |
| Kendi konumunu bildirme | – | ✓ | ✓ (test için) |
| Durum geçişi | RESOLVED → VERIFIED | Kendi işinde ASSIGNED → IN_PROGRESS → RESOLVED | Tüm geçerli geçişler |
| Bölge güncelleme ve parsel durum özeti | Kendi bölgeleri | – | Tümü |
| Telemetri ve arıza bildirimi (tekli ve toplu) | Kendi sahaları | – | Tümü |
| Cihaz anahtarı üretme / iptal | Kendi sahaları | – | Tümü |
| İş emri geçmişi | Görebildiği iş emirleri | Görebildiği iş emirleri | Tümü |
| SLA ve operasyon istatistikleri (`/stats`) | Kendi sahaları | Kendisine atananlar | Tümü |
| Kullanıcı rolleri | – | – | ✓ (kendi admin rolünü kaldıramaz) |

- Kimliği doğrulanmış ama rolü olmayan kullanıcılar `403` alır.
- Başka bir operatörün sahasına ait kayıtlara erişim denemeleri de `403` döner.
- Cihaz anahtarı bir rol değildir: yalnızca `/incidents/ingest`'te ve yalnızca kendi saha ve cihazı için geçerlidir.

### En yakın teknisyen önerisi (`ST_Distance`)

Teknisyenler sahadaki konumlarını `PUT /api/v1/users/me/location` ile bildirir. Son konum, `user_roles` tablosunda `geography(POINT, 4326)` olarak bildirildiği zamanla (`location_updated_at`) birlikte tutulur.

`GET /api/v1/work-orders/{id}/recommended-technicians`, konumu bilinen teknisyenleri iş emrine olan uzaklıklarına göre sıralar:

```sql
SELECT firebase_uid, email, ST_Distance(user_roles.location, <iş emri konumu>) AS distance_m
FROM user_roles
WHERE role = 'technician' AND location IS NOT NULL
ORDER BY distance_m
```

- İki taraf da `geography` olduğu için `ST_Distance` sonucu doğrudan **metre** cinsindendir ve elipsoid üzerinde hesaplanır.
- Hiç konum bildirmemiş teknisyenler listede yer almaz. Yanıttaki `location_updated_at` alanı konumun ne kadar güncel olduğunu gösterir.
- Teknisyen atamayı yalnızca admin yaptığı için öneriyi de yalnızca admin görür. Teknisyenlerin konumu böylece başka rollere açılmaz.
- Kontrol panelindeki atama listesi bu endpoint'i kullanır: teknisyenler en yakından başlayarak mesafeleriyle (`tech-1 (340 m)`) listelenir; konumu bilinmeyenler `(konum yok)` notuyla sonda yer alır.

### Cihaz kimlik doğrulaması

Saha cihazları kullanıcı hesabı yerine kendilerine verilen bir API anahtarıyla bildirim yapar.

- **Anahtar üretme:** Admin ya da sahanın sahibi operatör, `POST /api/v1/devices/keys` ile bir saha ve cihaz (`external_site_id` + `hardware_node_id`) için anahtar üretir. Ham anahtar (`dk_<önek>_<gizli kısım>`) **yalnızca bu yanıtta** döner.
- **Saklama:** Veritabanında yalnızca anahtarın SHA-256 hash'i ve listelerde anahtarı ayırt etmeye yarayan herkese açık öneki (`dk_0e1c680f`) tutulur. Ham anahtar kaybolursa yenisi üretilir.
- **Kullanım:** Cihaz `POST /api/v1/incidents/ingest` ve `POST /api/v1/telemetry/batch` isteklerine `X-Device-Key` header'ını ekler. Anahtar yalnızca tanımlandığı saha ve cihaz için geçerlidir; başka bir saha ya da cihaz adına gönderilen bildirim `403` alır. Geçersiz ya da iptal edilmiş anahtar `401` alır.
- **İptal:** `DELETE /api/v1/devices/keys/{id}` anahtarı pasifleştirir (`is_active = false`). Kayıt izlenebilirlik için silinmez.
- **İz:** Cihazın açtığı iş emirlerinde `reported_by_uid` değeri `device:<önek>` olur; hangi anahtarla açıldığı görülür.
- Operatör ve admin, elle bildirim ve test için kullanıcı kimliğiyle de ingest yapabilir. Teknisyen ingest yapamaz.

### Ingest hız sınırı

`POST /api/v1/incidents/ingest` ve `POST /api/v1/telemetry/batch`, her bildirim kaynağı için birlikte dakikada en fazla **60 istek** kabul eder. Bir toplu istek, içindeki ölçüm sayısından bağımsız olarak tek istek sayılır. Ayar `INGEST_RATE_LIMIT_PER_MINUTE` ile değiştirilebilir.
- **Kaynak:** Cihaz anahtarıyla gelen istekler anahtar başına (`device:<önek>`), kullanıcı istekleri UID başına sayılır. Bir cihazın aşırı istek göndermesi diğer cihazları etkilemez.
- **Aşım:** Sınırı aşan istek `429 Too Many Requests` alır. `Retry-After` header'ı kaç saniye sonra yeniden denenebileceğini söyler. Reddedilen istek hiçbir şey yazmaz ve sayaca eklenmez.
- **Yöntem:** Kayan pencere kullanılır: son 60 saniyedeki istekler sayılır, dakika başında sıfırlanan bir sayaç kullanılmaz.
- **Sınırlar:**
  - Sayaç kimlik doğrulamadan sonra çalışır; geçersiz anahtarla gelen istekler `401` alır ve sayılmaz.
  - Sayaç sunucu sürecinin belleğindedir. Birden fazla worker ya da replika çalışırsa her biri ayrı sayar, yani gerçek sınır sayılarıyla çarpılır. Bu durumda sayaç, tüm süreçlerin paylaştığı bir depoya taşınmalıdır.

### Çevrimdışı toplu telemetri (`/telemetry/batch`)

Kırsal sahalardaki gateway'ler bağlantı yokken ölçümleri biriktirir, bağlantı gelince `POST /api/v1/telemetry/batch` ile tek istekte en fazla **100 ölçüm** gönderir.

- **Aynı kurallar:** Her ölçüm tekli ingest ile aynı kurallardan geçer: bölge eşleştirme, nem ve pil eşikleri, açık iş emri varsa yenisini açmama.
- **Sıra ve tutarlılık:** Ölçümler istekteki sıraya değil `recorded_at` zamanına göre, en eskiden başlayarak işlenir. Paketin tamamı tek transaction'dır: ya hepsi yazılır ya hiçbiri.
- **Zaman damgası zorunlu:** Biriktirilmiş ölçüm, alındığı zamanı (`recorded_at`) taşımak zorundadır. Yoksa istek `422` alır.
- **Yetki:** Cihaz anahtarı yalnızca kendi saha ve cihazı için gönderebilir. Pakette tek bir yabancı ölçüm bile varsa paketin tamamı `403` alır. Kullanıcılar yalnızca kendi sahaları için gönderebilir.
- **Tekrar gönderime dayanıklılık:** Gateway yanıtı alamayıp paketi yeniden gönderebilir. Aynı saha, cihaz ve `recorded_at` değerine sahip bir ölçüm, `uq_telemetry_logs_reading` unique index'i sayesinde ikinci kez yazılmaz.
  - Daha önce kaydedilmiş bir ölçüm tamamen atlanır ve yeniden işlenmez. Böylece eski bir ölçümün yeniden gönderilmesi, arada çözülmüş bir arızayı yeniden açmaz.
  - Aynı kural tekli ingest'te (`duplicate: true`) ve `POST /api/v1/logs`'ta da geçerlidir.

Yanıt bir özettir:

| Alan | Anlamı |
|---|---|
| `ingested_count` | Bu istekte kaydedilen ölçümler |
| `duplicate_readings` | Daha önce kaydedildiği için atlanan ölçümler |
| `created_work_orders` | Açılan yeni iş emirleri |
| `deduplicated_count` | Arıza gösteren ama zaten açık bir iş emrine denk geldiği için yeni iş emri açmayan ölçümler |

### Parsel durum özeti (`/zones/{id}/status`)

`GET /api/v1/zones/{zone_id}/status`, mobil ya da web istemcideki bir parsel kartını tek çağrıyla besler:

- Bölgenin kendisi: ad, geometri ve tarım bilgisi
- Bölgenin içinde, herhangi bir cihazdan alınmış en son ölçüm: `hardware_node_id`, `moisture`, `battery_volts`, `valve_open`, `recorded_at`
- Bölgedeki açık (OPEN, ASSIGNED, IN_PROGRESS) iş emri sayısı

Ölçümler, ingest sırasında bölgeye bağlanır (`telemetry_logs.zone_id`). Bu yüzden son ölçüm, her istekte geometri sorgusu yapılmadan bir indeksle bulunur. "En son" ölçüm, varış sırasına göre değil `recorded_at` zamanına göre belirlenir; gecikmeli gelen eski bir ölçüm karttaki değeri değiştirmez.

### Değişiklik geçmişi

Her iş emri değişikliği, aynı transaction içinde `work_order_events` tablosuna yazılır. Değişiklik reddedilirse (`403`, `409`) olay da yazılmaz.

| Olay | Ne zaman | Kaydedilen |
|---|---|---|
| `CREATED` | İş emri açıldığında (elle ya da ingest ile) | `to_status = OPEN` |
| `ASSIGNED` | Teknisyen atandığında ya da değiştirildiğinde | `assigned_tech_uid` |
| `STATUS_CHANGED` | Her durum geçişinde | `from_status`, `to_status` |

Her kayıtta işlemi yapan `actor_uid` (kullanıcı UID'si ya da `device:<önek>`) ve zaman damgası bulunur. Geçmiş `GET /api/v1/work-orders/{id}/events` ile, iş emrini görebilen herkes tarafından okunur. Kontrol panelinde her kartın "Geçmiş" butonu bu akışı bir pencerede zaman sırasıyla gösterir.

### SLA ihlali

`is_sla_breached`, açık durumdaki (OPEN, ASSIGNED, IN_PROGRESS) ve `sla_deadline < now()` olan iş emirleri için `true` olur.

- Veritabanında saklanmaz; her okumada SQL ifadesi olarak hesaplanır, bu yüzden hiçbir zaman bayatlamaz.
- Filtre olarak kullanılabilir: `GET /api/v1/work-orders?sla_breached=true`.
- Kontrol paneli bu alanı kullanır: ihlaldeki işlerin kartı kırmızı ve "SLA İHLALİ" etiketli görünür, haritadaki noktası kırmızı çerçeve alır, üst çubuktaki Kritik SLA sayacının yanında ihlal sayısı gösterilir.

### SLA ve operasyon istatistikleri

`GET /api/v1/stats`, kullanıcının yetkili olduğu iş emirleri üzerinden sayaçları tek bir SQL sorgusuyla (`COUNT(*) FILTER (…)`) hesaplar. Kapsam `GET /work-orders` ile aynıdır: admin tüm sahalar, operatör kendi sahaları, teknisyen kendisine atanan işler.

| Alan | Anlamı |
|---|---|
| `open` | OPEN, ASSIGNED veya IN_PROGRESS durumundaki iş emirleri |
| `sla_at_risk` | Açık olup CRITICAL olan, SLA'sı aşılmış ya da SLA'sına 4 saatten az kalmış iş emirleri |
| `sla_breached` | Açık olup SLA süresi dolmuş iş emirleri (`is_sla_breached`) |
| `resolved` | RESOLVED veya VERIFIED durumundaki iş emirleri |
| `resolved_on_time` | `resolved_at ≤ sla_deadline` olan çözülmüş iş emirleri |
| `sla_compliance_pct` | `resolved_on_time / (resolved + sla_breached) × 100`; ölçülecek iş yoksa `null` |

- **Uyum yüzdesi:** Hâlâ açık olan ihlaller de uyumu düşürür. Böylece SLA'sı aşılmış bir işi kapatmamak oranı iyileştirmez.
- **Kontrol paneli:** Üst çubuktaki dört sayaç (Açık Arıza, Kritik SLA ve ihlal rozeti, Çözülen, SLA Uyumu) bu endpoint'ten beslenir. Böylece sayaçlar yalnızca ekrana yüklenen sayfayı değil, kullanıcının bütün iş emirlerini kapsar.

### Sağlık kontrolü

`GET /health` veritabanına `SELECT 1` gönderir. Yanıt gelirse `200 {"status": "ok", "database": "ok"}`, veritabanı erişilemezse ya da 3 saniye içinde yanıt vermezse `503 {"status": "unavailable", "database": "unreachable"}` döner. Böylece yük dengeleyici veya orkestratör, veritabanına ulaşamayan örneğe trafik göndermez.

### Yapısal loglama

Uygulamanın logları (`app.*`) stdout'a satır başına bir JSON nesnesi olarak yazılır. Bir middleware her istek için bir satır üretir:

```json
{"ts": "2026-12-14T11:41:55.096+00:00", "level": "INFO", "logger": "app.request", "message": "request", "request_id": "demo-check-1", "method": "GET", "path": "/health", "status": 200, "duration_ms": 4.2}
```

- **İstek kimliği:** İstekte geçerli bir `X-Request-ID` header'ı varsa (en fazla 64 karakter; harf, rakam, `.`, `_`, `-`) kullanılır; yoksa yeni bir kimlik üretilir. Kimlik yanıtın `X-Request-ID` header'ında döner. İstek sırasında yazılan diğer loglar, örneğin `/health`'in veritabanı hatası, aynı `request_id`'yi taşır.
- **Seviye:** `5xx` yanıtlar `ERROR`, diğerleri `INFO` seviyesinde loglanır. Uygulama hata fırlatırsa satır `status: 500` ile yine yazılır.
- **Gizlilik:** Yalnızca yol loglanır; sorgu parametreleri, header'lar ve gövde loglanmaz.
- Docker imajı ve Compose, uvicorn'un metin formatındaki erişim logunu kapatır (`--no-access-log`), böylece her istek tek bir satırla görünür.

## 4. Veri modeli

| Tablo | Temel alanlar |
|---|---|
| `user_roles` | `firebase_uid` (PK), `email` (unique), `full_name`, `role` (operator · technician · admin), `location` (geography POINT, son bilinen konum), `location_updated_at` |
| `zones` | `id`, `external_site_id`, `owner_uid`, `name`, `geometry`, `metadata_json` (JSONB; `crop_type`, `soil_type`, `min_moisture`, `max_moisture` ve serbest anahtarlar) |
| `work_orders` | `id`, `external_site_id`, `zone_id` (FK), `hardware_node_id`, `reported_by_uid`, `assigned_tech_uid` (FK), `incident_type`, `severity`, `status`, `location`, `priority_score`, `sla_deadline`, `created_at`, `resolved_at` |
| `telemetry_logs` | `id`, `external_site_id`, `hardware_node_id`, `event_type`, `moisture`, `battery_volts`, `rssi`, `valve_open`, `location`, `zone_id` (FK), `recorded_at`; (saha, cihaz, `recorded_at`) unique |
| `device_keys` | `id`, `external_site_id`, `hardware_node_id`, `key_prefix`, `key_hash` (SHA-256, unique), `is_active`, `created_at` |
| `work_order_events` | `id`, `work_order_id` (FK, cascade), `event_type`, `actor_uid`, `from_status`, `to_status`, `assigned_tech_uid`, `created_at` |

- Enum alanlar PostgreSQL'in native enum tipleriyle tutulur.
- `work_orders.is_sla_breached` bir sütun değil, okuma sırasında hesaplanan bir SQL ifadesidir.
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
pip install -r requirements-dev.txt    # çalışma zamanı + test bağımlılıkları (yalnızca çalışma zamanı: requirements.txt)

alembic upgrade head                 # PostGIS eklentisi, tablolar, indeksler
uvicorn app.main:app --reload       # her istek bir JSON log satırı yazar; uvicorn'un kendi erişim logu için: --no-access-log
```

- Sağlık kontrolü: `curl localhost:8000/health` → `{"status":"ok","database":"ok"}` (veritabanı erişilemezse `503`)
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

Gaziantep'te şunları yükler:

- İki bölge (`GZT-01` sahası): Kuzey Sulama Parseli (Antep fıstığı, killi-tınlı toprak, nem eşikleri %25–45) ve Güney Pompa Bölgesi
- Her bölgede, eşiklerin içinde kalan güncel bir ölçüm
- `admin-1`, `op-1`, `tech-1` ve `tech-2` kullanıcıları
- Teknisyen konumları: `tech-1` kuzey parselin yanında, `tech-2` pompa bölgesinde. Böylece her bölgedeki iş için farklı bir teknisyen en yakın çıkar.
- Farklı öncelik ve durumlarda altı iş emri ve bu durumlara giden değişiklik geçmişi

Script tekrar çalıştırılabilir:
- Kullanıcılar ve teknisyen konumları güncellenir.
- Demo sahası zaten varsa yeni bölge ya da iş emri eklenmez.
- Nem eşiği olmayan demo bölgesine demo tarım bilgisi yazılır; hiç ölçümü olmayan demo bölgesine bir ölçüm eklenir.

```bash
python -m scripts.seed_demo
```

Ardından http://localhost:8000/ adresindeki kontrol panelinde kullanıcı seçiciyle roller arasında geçiş yapabilirsiniz.

### Docker imajı

`Dockerfile`, `python:3.11-slim` üzerinde yalnızca çalışma zamanı bağımlılıklarını içeren, root olmayan bir kullanıcıyla çalışan bir üretim imajı üretir. İmaj güvenli tarafta başlar: `ENV=production` varsayılandır; geliştirme kimliği ve kontrol paneli kapalıdır ve Firebase servis hesabı dosyası verilmezse uygulama başlamaz. İmajın `HEALTHCHECK`'i `/health`'i kullanır, yani veritabanına ulaşamayan konteyner sağlıksız görünür.

```bash
docker build -t geo-field-ops-api .
docker run --rm -e DATABASE_URL=... geo-field-ops-api alembic upgrade head      # migration ayrı bir adım
docker run -d -p 8000:8000 -e DATABASE_URL=... \
  -e FIREBASE_CREDENTIALS_PATH=/run/secrets/firebase.json \
  -v /güvenli/yol/servis-hesabi.json:/run/secrets/firebase.json:ro geo-field-ops-api
```

Yerelde veritabanı ve API'yi birlikte çalıştırmak için `docker compose up --build api` yeterlidir. Compose'daki `api` servisi aynı imajı `ENV=development` ile çalıştırır, önce migration'ları uygular ve kontrol panelini http://localhost:8000/ adresinde açar.

### Testler

```bash
ruff check .                         # linter (kurallar pyproject.toml'da)
pytest                               # 71 birim testi; veritabanı gerektirmez

# Tüm paket (148 test), gerçek PostGIS üzerinde:
TEST_DATABASE_URL=postgresql+asyncpg://<kullanıcı>@localhost:5432/geo_field_ops_test pytest
```

- Entegrasyon testleri şunları kapsar:
  - PostGIS akışı (`ST_Covers`, `ST_DWithin`)
  - Rol ve saha izolasyonunun 403 senaryoları
  - Rol bazlı durum geçişleri
  - Ingest isteklerinin tekrarlara karşı güvenliği
  - Aynı anda gönderilen 8 isteğin tek iş emri üretmesi
  - Cihaz anahtarlarının hash'lenerek saklanması, saha ve cihaz kapsamı, iptal
  - Değişiklik geçmişi, SLA ihlali filtresi ve `0003` migration'ının geçmiş verisini doldurması
  - Firebase kimliğinden rolün çözülmesi (doğrulama mock'lanarak)
  - Teknisyen konumu bildirme ve `ST_Distance` ile metre bazlı sıralama (mesafeler haversine hesabıyla karşılaştırılır)
  - Düşük pil eşiğiyle iş emri açılması ve tekrarında yenisinin açılmaması
  - Ingest hız sınırı (`429`, `Retry-After`, kaynak başına ayrı sayaç)
  - `/stats` sayaçlarının rol kapsamı, SLA uyum yüzdesi ve liste endpoint'iyle tutarlılığı
  - Parsel nem eşikleri: sulama arızası ve aşırı sulama iş emirleri, sınır değerler, vana kapalıyken yüksek nem, eşiklerin güncellenmesi, veritabanı CHECK constraint'i
  - Toplu telemetri: özet sayaçlar, yeniden gönderilen paket, çözülmüş arızanın eski ölçümle yeniden açılmaması, en eskiden başlayan işleme, cihaz kapsamı, 100 ölçüm sınırı, ortak hız sınırı
  - Parsel durum özeti ve `0005` migration'ı (eski ölçümlerin bölgeye bağlanması, mükerrer ölçümlerin silinmesi, yeni olay tiplerinin geri alınması)
- Birim testleri şunları kapsar:
  - Firebase token doğrulaması (`verify_id_token` mock'lanarak: geçerli, süresi dolmuş, geçersiz, anahtar sunucusuna ulaşılamıyor)
  - `/health`'in `503` senaryoları
  - Kayan pencereli hız sınırlayıcı (sahte saatle) ve pil eşiği kuralı
  - JSON log satırları ve `X-Request-ID` davranışı
- Her test şemayı migration'larla sıfırdan kurar (`downgrade base` → `upgrade head`). `TEST_DATABASE_URL`'ye yalnızca silinebilir bir test veritabanı verin.

### Sürekli entegrasyon (GitHub Actions)

`.github/workflows/ci.yml` her push ve pull request'te iki iş çalıştırır:

1. **Lint, migration'lar ve testler:** `ruff check .` çalıştırır. Ardından `postgis/postgis:16-3.4` servis konteynerini başlatır, test veritabanını oluşturur, `alembic upgrade head` ve `alembic check` çalıştırır ve tüm `pytest` paketini entegrasyon testleriyle birlikte çalıştırır.
2. **Docker imajı:** İmajı derler, migration'ları imajın içinden uygular, konteyneri başlatır ve `/health`'in `200` döndüğünü doğrular.

## 6. Örnek istekler

Kullanıcı isteklerinde yerel geliştirme kimliği (`X-Dev-User-Uid`) kullanılır. Production'da bunun yerine `Authorization: Bearer <Firebase ID token>` gönderilir. Cihazlar her ortamda `X-Device-Key` kullanır.

**Operatör bir saha bölgesi tanımlar:**

```bash
curl -X POST localhost:8000/api/v1/zones -H 'X-Dev-User-Uid: op-1' -H 'Content-Type: application/json' -d '{
  "external_site_id": "SITE-1", "name": "Kuzey parseli",
  "geometry": {"type": "Polygon", "coordinates": [[[28.99,40.99],[29.01,40.99],[29.01,41.01],[28.99,41.01],[28.99,40.99]]]}
}'
```

**Operatör cihaz için anahtar üretir:**

```bash
curl -X POST localhost:8000/api/v1/devices/keys -H 'X-Dev-User-Uid: op-1' -H 'Content-Type: application/json' \
  -d '{"external_site_id": "SITE-1", "hardware_node_id": "N-1"}'
```

```json
{"id": "c51b…", "external_site_id": "SITE-1", "hardware_node_id": "N-1", "key_prefix": "dk_0e1c680f",
 "is_active": true, "created_at": "…", "key": "dk_0e1c680f_RuYy…"}
```

`key` bir daha gösterilmez; cihaza bu değer yüklenir.

**Cihaz arıza bildirir (`/incidents/ingest`):**

```bash
curl -i -X POST localhost:8000/api/v1/incidents/ingest -H 'X-Device-Key: dk_0e1c680f_RuYy…' -H 'Content-Type: application/json' -d '{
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
    "reported_by_uid": "device:dk_0e1c680f",
    "priority_score": 100, "sla_deadline": "…(+4 saat)", "is_sla_breached": false,
    "location": {"type": "Point", "coordinates": [29, 41]}
  }
}
```

Aynı istek tekrar gönderilirse (yeniden deneme ya da cihazın sonraki sinyali) ölçüm yine loglanır ama yeni iş emri açılmaz. Ölçüm burada `recorded_at` taşımadığı için sunucu zamanıyla kaydedilir; aynı `recorded_at` ile tekrar gönderilen bir ölçüm ise ikinci kez yazılmaz ve yanıt `duplicate: true` olur. Yanıt `200 OK` olur ve mevcut iş emri döner:

```json
{"telemetry_log_id": 2, "created": false, "work_order": {"id": "6f1c…", "status": "OPEN", "…": "…"}}
```

`event_type` bir arıza değilse (örneğin `"reading"`) yalnızca telemetri kaydedilir ve yanıt `{"created": false, "work_order": null}` olur. Aynı anahtarla başka bir `hardware_node_id` adına gönderilen bildirim `403` alır.

Arıza bildirmeyen bir ölçümde pil gerilimi 3,3 V'un altındaysa sunucu yine iş emri açar:

```bash
curl -i -X POST localhost:8000/api/v1/incidents/ingest -H 'X-Device-Key: dk_0e1c680f_RuYy…' -H 'Content-Type: application/json' -d '{
  "external_site_id": "SITE-1", "hardware_node_id": "N-1",
  "latitude": 41.0, "longitude": 29.0, "event_type": "reading", "battery_volts": 3.1
}'
# → 201, "created": true, "incident_type": "LOW_BATTERY", "severity": "MEDIUM"
```

Aynı anahtarla bir dakika içinde 60'tan fazla istek gönderilirse:

```
HTTP/1.1 429 Too Many Requests
retry-after: 17

{"detail": "Rate limit of 60 ingest requests per minute exceeded"}
```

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

**Teknisyen konumunu bildirir, admin en yakın teknisyenleri görür (`ST_Distance`):**

```bash
curl -X PUT localhost:8000/api/v1/users/me/location -H 'X-Dev-User-Uid: tech-1' \
  -H 'Content-Type: application/json' -d '{"latitude": 41.003, "longitude": 29.0}'
curl localhost:8000/api/v1/work-orders/<id>/recommended-technicians -H 'X-Dev-User-Uid: admin-1'
```

```json
[
  {"firebase_uid": "tech-1", "email": "tech-1@example.com", "full_name": null, "distance_m": 333.2, "location_updated_at": "…"},
  {"firebase_uid": "tech-2", "email": "tech-2@example.com", "full_name": null, "distance_m": 1682.7, "location_updated_at": "…"}
]
```

**Parsele ürün ve nem eşiklerini tanımlama:**

```bash
curl -X PATCH localhost:8000/api/v1/zones/<zone-id> -H 'X-Dev-User-Uid: op-1' -H 'Content-Type: application/json' -d '{
  "metadata_json": {"crop_type": "pistachio", "soil_type": "clay-loam", "min_moisture": 25, "max_moisture": 45}
}'
```

Bu parselde vana açıkken %52 nem ölçen bir cihaz OVER_IRRIGATION (CRITICAL, öncelik 95), %18 nem ölçen bir cihaz IRRIGATION_FAILURE (HIGH, öncelik 70) iş emri açar.

**Gateway biriken ölçümleri toplu gönderir:**

```bash
curl -X POST localhost:8000/api/v1/telemetry/batch -H 'X-Device-Key: dk_0e1c680f_RuYy…' -H 'Content-Type: application/json' -d '{
  "readings": [
    {"external_site_id": "SITE-1", "hardware_node_id": "N-1", "latitude": 41.0, "longitude": 29.0,
     "event_type": "reading", "moisture": 20.0, "valve_open": false, "recorded_at": "2026-12-14T05:05:00Z"},
    {"external_site_id": "SITE-1", "hardware_node_id": "N-1", "latitude": 41.0, "longitude": 29.0,
     "event_type": "reading", "moisture": 19.0, "valve_open": false, "recorded_at": "2026-12-14T05:10:00Z"}
  ]
}'
```

```json
{"ingested_count": 2, "duplicate_readings": 0, "created_work_orders": 1, "deduplicated_count": 1}
```

Aynı paket tekrar gönderilirse hiçbir şey yazılmaz: `{"ingested_count": 0, "duplicate_readings": 2, "created_work_orders": 0, "deduplicated_count": 0}`.

**Parsel kartı:**

```bash
curl localhost:8000/api/v1/zones/<zone-id>/status -H 'X-Dev-User-Uid: op-1'
```

```json
{
  "zone": {"id": "…", "name": "Kuzey Sulama Parseli", "metadata_json": {"crop_type": "pistachio", "min_moisture": 25, "max_moisture": 45, "…": "…"}, "…": "…"},
  "latest_reading": {"hardware_node_id": "N-1", "moisture": 19.0, "battery_volts": null, "valve_open": false, "recorded_at": "2026-12-14T05:10:00Z"},
  "open_work_orders": 1
}
```

**Operasyon ve SLA sayaçları (`/stats`):**

```bash
curl localhost:8000/api/v1/stats -H 'X-Dev-User-Uid: op-1'
```

```json
{"open": 6, "sla_at_risk": 5, "sla_breached": 2, "resolved": 3, "resolved_on_time": 3, "sla_compliance_pct": 60.0}
```

Bu örnekte 3 iş süresinde çözülmüş, 2 açık iş SLA'yı aşmış: 3 / (3 + 2) = %60.

**SLA'sı aşılmış açık işler ve bir iş emrinin geçmişi:**

```bash
curl "localhost:8000/api/v1/work-orders?sla_breached=true" -H 'X-Dev-User-Uid: op-1'
curl localhost:8000/api/v1/work-orders/<id>/events -H 'X-Dev-User-Uid: op-1'
```

```json
[
  {"id": 1, "event_type": "CREATED", "actor_uid": "device:dk_0e1c680f", "from_status": null, "to_status": "OPEN", "assigned_tech_uid": null, "created_at": "…"},
  {"id": 2, "event_type": "ASSIGNED", "actor_uid": "admin-1", "from_status": null, "to_status": null, "assigned_tech_uid": "tech-1", "created_at": "…"},
  {"id": 3, "event_type": "STATUS_CHANGED", "actor_uid": "admin-1", "from_status": "OPEN", "to_status": "ASSIGNED", "assigned_tech_uid": null, "created_at": "…"}
]
```

## 7. Proje yapısı

```
app/
  main.py                  FastAPI uygulaması, /health, CORS, istek logu middleware'i, /api/v1, kontrol paneli (/)
  web/index.html           Tek sayfalık kontrol paneli (harita + iş emri akışı)
  core/config.py           .env tabanlı ayarlar (pydantic-settings)
  core/security.py         Firebase ID token doğrulama, yerel geliştirme kimliği, cihaz anahtarı üretimi
  core/triage.py           Önem, öncelik, SLA, pil eşiği, durum ve rol geçiş kuralları
  core/rate_limit.py       Bellek içi kayan pencereli hız sınırlayıcı (ingest)
  core/logging.py          JSON log formatı, istek kimliği
  api/deps.py              Rol ve cihaz anahtarı çözümleme, saha erişim kontrolleri
  api/v1/                  users · zones · work_orders · incidents · telemetry · logs · devices · stats
  services/work_orders.py  Bölge çözümleme, tekrarlara karşı güvenli iş emri açma, değişiklik geçmişi
  services/telemetry.py    Tek bir ölçümün ingest akışı (tekli ve toplu ingest ortak kullanır)
  models/  schemas/        SQLAlchemy modelleri, Pydantic v2 şemaları (GeoJSON)
  db/session.py            Async engine ve session dependency
migrations/                Alembic (async); 0001 şema, 0002 tekrar önleme indeksi, 0003 cihaz anahtarları ve geçmiş,
                           0004 kullanıcı konumu, 0005 sulama olayları, nem eşikleri, telemetri bölgesi ve tekilliği
scripts/seed_demo.py       Demo verisi (Gaziantep)
tests/                     Birim testleri; tests/integration → PostGIS gerektirir
Dockerfile                 Üretim imajı (yalnızca çalışma zamanı bağımlılıkları, root olmayan kullanıcı)
docker-compose.yml         PostGIS (db) ve isteğe bağlı API (api) servisleri
.github/workflows/ci.yml   PostGIS servisiyle migration + test; imaj derleme ve /health kontrolü
requirements.txt           Çalışma zamanı bağımlılıkları; requirements-dev.txt test araçlarını ve ruff'ı ekler
pyproject.toml             pytest ve ruff ayarları
docs/dashboard.png         Kontrol paneli ekran görüntüsü
LICENSE                    MIT lisansı
```

**Migration iş akışı:**

```bash
alembic revision --autogenerate -m "açıklama"
alembic upgrade head
alembic check                       # modeller ile migration'lar arasında fark var mı
```

`0002` migration'ı, aynı saha, cihaz ve arıza tipi için birden fazla açık iş emri bulunan bir veritabanında başarısız olur. Böyle bir durumda önce mükerrer kayıtları kapatın.

`0003` migration'ı mevcut her iş emri için, `created_at` zamanıyla ve `reported_by_uid` adına bir `CREATED` olayı ekler. Migration'dan önceki atama ve durum değişiklikleri bilinmediği için geçmişe eklenmez.

`0005` migration'ı için:
- Bir bölgede geçersiz nem eşiği varsa (ör. `min_moisture ≥ max_moisture`) eklenen CHECK constraint yüzünden başarısız olur; önce o bölgenin `metadata_json` alanını düzeltin.
- Mevcut ölçümleri, konumlarını kapsayan en küçük bölgeye bağlar.
- Aynı saha, cihaz ve `recorded_at` değerine sahip mükerrer ölçümlerden yalnızca ilkini tutar.
- Geri alınırken (`downgrade`) PostgreSQL enum değerlerini silemediği için `incident_type` tipi yeniden oluşturulur. IRRIGATION_FAILURE ve OVER_IRRIGATION tipindeki iş emirleri ve geçmişleri silinir.

## Lisans

[MIT](LICENSE) © 2026 Selin Özdemir
