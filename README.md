# PayHoppa Observability, SLO & Alerting Hub

**PayHoppa** fintech ekosistemi için AWS `eu-central-1` (Frankfurt) bölgesinde çalışacak şekilde tasarlanmış, üretim standartlarında sunucusuz (serverless) **Gözlemlenebilirlik, SLO İzleme, Alarm ve Olay Müdahale Merkezi (NOC)**.

Tüm PayHoppa çekirdek mikroservislerinden (`webhook-engine`, `fraud-engine`, `ledger-settlement`, `reconciliation`, `event-bus`, `saga-refund`, `ratelimiter`) gelen gecikme (`latency_ms`) ve hata oranı (`error_rate`) telemetrilerini toplar, SLO eşiklerini anlık değerlendirir, ihlallerde otomatik olay (`Incident`) açar, Amazon SNS üzerinden bildirim yayınlar ve AWS CloudWatch EMF (Embedded Metric Format) logları üretir.

---

## Mimari Diyagram

```mermaid
flowchart LR
    UI["NOC Kontrol Paneli<br/>(frontend/index.html)"] -->|"HTTPS / Function URL<br/>(Auth: NONE, CORS)"| FN["ObservabilityFunction<br/>Python 3.12 (arm64)"]
    SVC["PayHoppa Servisleri<br/>(7 Mikroservis)"] -->|"POST /telemetry"| FN
    FN -->|"Metrik Kaydı / Sorgu"| DDB1[("DynamoDB<br/>ServiceMetricsTable")]
    FN -->|"Olay Açma / Güncelleme"| DDB2[("DynamoDB<br/>IncidentsTable")]
    FN -->|"WARNING / CRITICAL Alarm"| SNS["Amazon SNS<br/>AlertsTopic"]
    FN -->|"Yapılandırılmış EMF JSON"| CW["Amazon CloudWatch<br/>Logs & Metrics"]
```

---

## SLO Eşik Tablosu

Telemetri alındığında `evaluate_slo()` fonksiyonu aşağıdaki eşiklere göre servis sağlığını sınıflandırır:

| Seviye | Gecikme (`latency_ms`) | Hata Oranı (`error_rate`) | Aksiyon |
| :--- | :--- | :--- | :--- |
| **HEALTHY** | `< 800 ms` | `< %2.0` | Metrik kaydedilir, CloudWatch EMF logu üretilir. |
| **WARNING** | `>= 800 ms` | `>= %2.0` | `IncidentsTable` üzerinde `OPEN` olay açılır, SNS bildirimi gönderilir. |
| **CRITICAL** | `>= 1500 ms` | `>= %5.0` | `IncidentsTable` üzerinde `OPEN` olay açılır, acil SNS bildirimi gönderilir. |

---

## API Uç Noktaları

Tek bir AWS Lambda Function URL üzerinden sunulan REST uç noktaları:

| Metot & Yol | Açıklama | Örnek İstek / Not |
| :--- | :--- | :--- |
| `POST /telemetry` | Servis telemetrisi alır, kaydeder ve SLO kontrolü yapar. | `{"service":"fraud-engine","latency_ms":950,"error_rate":2.5,"requests_count":320,"status":"WARNING"}` |
| `GET /overview` | 7 PayHoppa servisinin son durumunu, ortalama gecikmeyi ve açık olay sayısını döner. | `summary` ve `services` dizisi döner. |
| `GET /incidents` | Tüm `OPEN`, `ACKNOWLEDGED` ve `RESOLVED` olayları yeniden eskiye sıralı listeler. | `incidents` listesi ve `count` döner. |
| `POST /incidents/{incident_id}/status` | Olay durumunu günceller ve çözüm notu kaydeder. | `{"status":"ACKNOWLEDGED" \| "RESOLVED","note":"..."}` |
| `OPTIONS /*` | Preflight istekleri için başlıksız `200 OK` döner (çift CORS başlığı oluşmaz). | CORS, SAM `FunctionUrlConfig.Cors` bloğundan yönetilir. |

---

## Klasör Yapısı

```text
payhoppa-observability-alerting-hub/
├── .github/
│   └── workflows/
│       └── ci.yml                  # GitHub Actions CI (pytest, node --check, sam validate)
├── backend/
│   ├── requirements.txt            # Python bağımlılıkları (boto3)
│   ├── src/
│   │   └── handler.py              # Lambda handler, SLO motoru, EMF loglama
│   └── tests/
│       └── test_observability.py   # pytest birim testleri
├── frontend/
│   ├── index.html                  # Yeşil & krem temalı NOC kontrol paneli
│   └── app.js                      # API istemcisi, simülatör ve olay yönetimi
├── infrastructure/
│   └── template.yaml               # AWS SAM şablonu (eu-central-1, arm64)
├── .gitignore
└── README.md
```

---

## Yerel Kurulum, Doğrulama ve Dağıtım

### 1. Birim Testleri ve Sözdizimi Kontrolü

```bash
# Python bağımlılıklarını kurun
pip install -r backend/requirements.txt pytest

# Birim testlerini çalıştırın
python -m pytest -v

# Frontend JavaScript sözdizimi kontrolü
node --check frontend/app.js

# AWS SAM şablon doğrulaması
sam validate --lint -t infrastructure/template.yaml --region eu-central-1
```

### 2. AWS `eu-central-1` Bölgesine Dağıtım

```bash
sam build -t infrastructure/template.yaml

sam deploy \
  --guided \
  --stack-name payhoppa-observability-hub \
  --region eu-central-1 \
  --capabilities CAPABILITY_IAM
```

Dağıtım sonrasında çıktı olarak verilen `ObservabilityApiUrl` değerini `frontend/index.html` ekranının sağ üstündeki API URL kutusuna yapıştırıp **Bağlan** butonuna tıklayarak NOC panelini kullanmaya başlayabilirsiniz.

---

## Canlı AWS Ortamı (`eu-central-1`)

| Bileşen | Değer |
| :--- | :--- |
| **Stack Name** | `payhoppa-observability-hub` |
| **Bölge** | `eu-central-1` |
| **API URL (`ObservabilityApiUrl`)** | `https://cponfesh3qwol5cvlaxzw7u7sa0xpvpt.lambda-url.eu-central-1.on.aws/` |
| **SNS Topic (`AlertsTopicArn`)** | `arn:aws:sns:eu-central-1:228490195056:payhoppa-observability-hub-alerts` |
| **Metrik Tablosu (`ServiceMetricsTableName`)** | `payhoppa-observability-hub-service-metrics` |
| **Olay Tablosu (`IncidentsTableName`)** | `payhoppa-observability-hub-incidents` |

### Canlı Doğrulama Sonuçları (17.12.2026)

- **Yerel Kontroller:**
  - `python -m pytest -v`: **5/5 passed**
  - `sam validate --lint -t infrastructure/template.yaml --region eu-central-1`: **Geçerli**
  - `node --check frontend/app.js`: **Hatasız**
- **Canlı Ortam Testleri:**
  - `fraud-engine` (`inc-12ad34c7b5`): `WARNING` / `OPEN` — `error_rate 2.5% >= 2.0%; latency_ms 950.0ms >= 800ms`
  - `ledger-settlement` (`inc-f2e6a47fb7`): `CRITICAL` / `OPEN` — `error_rate 12.0% >= 5.0%; latency_ms 2200.0ms >= 1500ms`
  - Olay yaşam döngüsü (`OPEN` -> `ACKNOWLEDGED` -> `RESOLVED`) canlı API üzerinden doğrulandı.

---

## PayHoppa 8 Projeli Fintech Mikroservis Serisi

| # | Proje / Servis | Sorumluluk Alanı |
| :---: | :--- | :--- |
| 1 | `webhook-engine` | Güvenilir webhook teslimatı, HMAC imzalama ve retry mekanizması |
| 2 | `fraud-engine` | Gerçek zamanlı işlem risk skorlaması ve sahtecilik tespiti |
| 3 | `ledger-settlement` | Çift taraflı muhasebe defteri (double-entry ledger) ve takas işlemleri |
| 4 | `reconciliation` | Banka / PSP mutabakatı ve tutarsızlık raporlaması |
| 5 | `event-bus` | Alan olaylarının (domain events) dağıtık yönlendirilmesi |
| 6 | `saga-refund` | Dağıtık iade süreçleri için Saga orkestrasyonu ve telafi adımları |
| 7 | `ratelimiter` | API hız sınırlandırma ve kota yönetimi |
| 8 | `observability-alerting-hub` | Tüm servisler için merkezi SLO izleme, CloudWatch EMF, SNS alarm ve olay yönetimi |
