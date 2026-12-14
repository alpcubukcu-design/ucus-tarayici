# Uçuş Tarayıcı

Uzak Asya'dan İstanbul'a **en ucuz dönüş rotasını** arar. Sabit bir plan yoktur: bölgedeki her şehir hem ara durak hem dönüş noktası olabilir. Hangi zincir en ucuzsa o seçilir.
GitHub Actions'ta 10 dakikada bir kendiliğinden çalışır, ücretsizdir ve bilgisayarın açık olması gerekmez. Bildirimler telefona **ntfy** uygulamasıyla gelir.

## Nasıl çalışıyor
- **Bölge:** Seul, Tokyo, Osaka, Pekin, Şanghay, Hangzhou, Guangzhou, Şenzen, Hong Kong, Bangkok, Singapur, Kuala Lumpur
- **Başlangıç:** Seul, 26 Ocak 2027'den itibaren
- **Ara uçuşlar:** bölge içi, 26 Ocak – 5 Şubat arası, en fazla 2 ara durak. Her uçuş bir öncekinden en az 1 gün sonra olmalı.
- **Dönüş:** bölgedeki herhangi bir şehirden İstanbul'a, 2-6 Şubat
- **Kara yolu geçişleri:** Yakın şehirler arasında geçiş hesaba katılıyor (⇢ ile gösterilir): SIN↔KUL, HKG↔Şenzen↔Guangzhou, Şanghay↔Hangzhou, Tokyo↔Osaka.
- **Süre sınırı:** Her uçuşun toplam süresi, aktarmalar dahil, en fazla 20 saat.

Örnek rota: Seul → Pekin → Şanghay ⇢ Hangzhou → İstanbul.

## Tarama sıklığı ve titizlik
- **Dönüş ayakları 10 dakikada bir taranır.** Önce ay bazında tek sorgu yapılır, veri çıkmayan günler ayrıca tek tek sorgulanır. Hiçbir gün atlanmaz.
- **Bölge içi uçuşlar 3 saatte bir yenilenir.** Bunun için Travelpayouts'un `grouped_prices` metodu kullanılır; her gün için en ucuz bilet tek sorguda gelir.
- **Güvenlik ağı:** Bir şehre ulaşım verisi gelmese bile o şehirden ucuz dönüş varsa ayrıca haber verilir.

## Eşikler (3 kişinin toplamı, `config.json` → `esikler`)
- Rota ≤ 15.000 TL → 🚨 uyarı
- Rota ≤ 10.000 TL → 🔥 süper fiyat
- Seul'den tek ara uçuş ≤ 6.000 TL → 🔀 fırsat bildirimi

## Kurulum (bir kerelik)
1. **GitHub:** `ucus-tarayici` adında **Public** bir repo oluştur. Public repoda Actions sınırsız ve ücretsiz; private repoda 10 dakikalık tarama ücretsiz kotayı aşar. *Add file → Upload files* ile bu klasörün içindekileri sürükle. `.github` klasörü ve `.gitignore` dosyası da dahil olmalı.
2. **Travelpayouts:** travelpayouts.com'a üye ol ve Aviasales programına katıl. API token'ı profil sayfasındaki *API token* bölümünde bulursun.
3. **Telefon (ntfy):** Play Store'dan **ntfy** uygulamasını kur. **+** ile sana verilen kanal adına abone ol (sunucu: ntfy.sh). Ardından:
   - **Ayarlar →** *Keep alerting for highest priority* seçeneğini aç. Süper fiyat geldiğinde sen kapatana kadar çalar.
   - **Kanal ayarları →** en yüksek öncelik için *Rahatsız etme modunu geçersiz kıl*.
   - **Xiaomi/HyperOS:** Uygulama bilgisi → Pil tasarrufu → **Kısıtlama yok**, ayrıca **Otomatik başlatma** açık. Bunu yapmazsan sistem bildirimleri geciktirebilir.
4. **Gizli anahtarlar:** Repo → *Settings → Secrets and variables → Actions → New repository secret* yolundan şu ikisini ekle:
   - `TP_TOKEN`: Travelpayouts token
   - `NTFY_TOPIC`: kanal adı (gizli tut; adı bilen herkes okuyabilir)
5. **İlk çalıştırma:** *Actions* sekmesi → *Ucus Tarayici* → *Run workflow*. İlk tarama 2-4 dakika sürer.

**Public repoda görünenler:** kod, ayarlar (şehirler, tarihler, eşikler) ve fiyat geçmişi.
**Görünmeyenler:** Travelpayouts token ve ntfy kanal adı (Secrets'ta durur).

## Bildirimler
- 🔥 **10.000 TL altı rota:** En yüksek öncelik; ısrarlı alarm, sen kapatana kadar çalar.
- 🚨 **10-15 bin TL rota:** Yüksek öncelikli bildirim. Her uçuş ayrı satırda yazar; bildirime dokununca ilk uçuşun Skyscanner sayfası açılır, altındaki düğmeler her uçuşu ayrı açar. Linkler 2 yetişkin + 1 çocuk (8 yaş) olarak açılır.
- 🛫 **Dönüş ayağı:** Ucuz bir X → İstanbul uçuşu varsa, X'e ulaşım verisi olmasa bile haber verilir.
- 📊 **Günlük rapor:** Her sabah 09:00'dan sonraki ilk taramada gelir. İçinde Seul'den direkt dönüş, en ucuz rota, diğer ucuz rotalar, şehir şehir dönüş fiyatları, trend (dün / 3 gün / 1 hafta önce, 🏆 en düşük) ve veri gelmeyen şehirler bulunur. Ayrıca 📈 grafik gönderilir. Bu bildirim sessiz gelir.
- ⏰ **İptal kararı:** `karar.iptal_son_gun` alanına tarihi yazarsan (`"2027-01-10"` gibi) son 3 gün boyunca her gün "tut / iptal et" özeti gelir.
- 🔻 **Dip / 📉 rekor düşük:** Her rota için; fiyat son 3 günün medyanının %15 altına inerse ya da takip başından beri en düşük seviyeye gelirse sınırdan bağımsız haber verir (`config.json` → `dip`).
- ⚠️ **Sorun:** Token hatası, sorguların çoğunun başarısız olması veya çökme durumunda gelir.

**Günlük rapor gelmiyorsa sistem çalışmıyor demektir.**

## Notlar
- Fiyatlar Travelpayouts'tan gelir: son 48 saatte yapılan aramalardan önbelleğe alınmış kişi başı fiyatlardır. Satın almadan önce mutlaka Skyscanner'da canlı teyit et.
- Ayrı biletlerle zincir kurulursa bir uçuş rötar yaparsa sonraki bilet yanar. Bu yüzden ara uçuşlar arasında en az 1 gün bırakılıyor.
- GitHub zamanlanmış görevleri yoğunlukta gecikebilir; 10 dakikalık aralık pratikte 10-20 dakika olabilir.
- Fiyat geçmişi saatte bir yazılır, bildirimler ise her taramada kontrol edilir.
- Bölge içi uçuş önbelleği (`data/edges.json`) git'e değil GitHub cache'e yazılır, repo şişmez. Fiyat geçmişi `data/history.csv` dosyasında birikir.
- 6 Şubat 2027'den sonra tarama kendiliğinden durur.

## 📈 Tüm güzergâhlar

4 saatte bir otomatik güncellenir. Fiyatlar 3 kişinin toplamı; bantlar güçlü / orta / zayıf sinyal eşiklerini gösterir.

![Tüm güzergâhların fiyat grafiği](data/rotalar.png)
