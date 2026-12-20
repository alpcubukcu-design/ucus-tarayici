# Uçuş Tarayıcı

## Çin, Japonya ve Kore · 25 Ocak – 3 Şubat 2027

25 Ocak’ta Pekin veya Seul’e varış ve 4 Şubat’ta Seul’den dönüş arasında tek yön uçak biletlerini izler. Tarihler kalkış yerinin takvimine göredir. 25 Ocak için ilk uçuşun iniş saatini, 3 Şubat için Seul’e varış saatini kontrol edin. Bağımsız biletler arasında aktarma garantisi yoktur.

| Kalkış | Varış | Tarihler |
| --- | --- | --- |
| Şanghay Hongqiao ve Pudong | Gimpo ve Incheon | 30 Ocak – 3 Şubat |
| Hangzhou, Ningbo, Nanjing | Incheon | 30 Ocak – 3 Şubat |
| Şanghay | Busan | 30 Ocak – 2 Şubat |
| Şanghay | Tokyo | 28–29 Ocak ve 1–2 Şubat |
| Seul | Tokyo | 28–29 Ocak |
| Pekin | Hangzhou, Osaka | 25–31 Ocak |
| Seul | Osaka | 25–31 Ocak |
| Pekin | Tokyo | 25–31 Ocak |
| Pekin | Incheon | 25 Ocak – 3 Şubat |
| Şanghay, Hangzhou, Nanjing | Osaka | 27 Ocak – 1 Şubat |
| Hangzhou, Nanjing | Tokyo | 27 Ocak – 1 Şubat |
| Tokyo, Osaka | Şanghay | 27 Ocak – 1 Şubat |
| Tokyo, Osaka | Incheon | 28 Ocak – 3 Şubat |
| Tokyo, Osaka | Busan | 28 Ocak – 2 Şubat |

## Genel arama · 30 Ocak – 3 Şubat 2027

Çin → Seul, Çin → Güney Kore ve Şanghay → Güney Kore için Travelpayouts aylık takviminden aday şehirler alınır. İki ülke kodu aynı sorguda hata verdiği için Çin → Güney Kore araması 14 Kore şehir koduna ayrılır. Çin → Seul sorgusu bir kez yapılır. Ek olarak config.json içindeki ek_kontrol hatları taranır. Tarihli tek yön sorgusunda fiyatı bulunan seçenekler kullanılır. Önbellek tüm uçuşları kapsamaz.

Dört saatte bir ayrı ntfy tablosu, üç arama ve ilgili sabit hatlar arasında bulunan en ucuz 10 kalkış–varış–gün seçeneğini gösterir. Aynı hat ve gün için en düşük fiyat tek alarmda izlenir. Uzak şehirler de dahildir. Kara ulaşımı ve olası konaklama masraflarını ayrıca hesaplayın.

## Bildirimler

- GitHub Actions her 10 dakikada bir çalışacak şekilde ayarlıdır. GitHub çalışmaları geciktirebilir.
- Travelpayouts önbelleğindeki kişi başı fiyat üçle çarpılır. Çocuk indirimi, bagaj ve tren dahil olmayabilir. Bildirimdeki bağlantıyla iki yetişkin ve bir çocuk için güncel fiyatı kontrol edin.
- Tek yönde aile tahmini en fazla 12.000 TL olduğunda ntfy alarmı gönderilir. Aynı tarih ve hat için yeni alarm, fiyat son uyarıdan en az %3 düştüğünde veya eşik üstünden tekrar uygun aralığa girdiğinde gelir.
- İlk taramada ve sonraki günlerde TSİ 09.00 sonrasında günlük özet, fiyat varsa dört saatte bir rota grafiği gönderilir. Saatlik kayıtlar data/history.csv dosyasına eklenir.
- Veri bulunmaması koltukların tükendiğini göstermez. Çin saatiyle 4 Şubat başladığında API sorguları durur.
- Hatlar ve günler config.json içindeki ara_takip bölümündedir. GitHub Actions sırlarında TP_TOKEN ve NTFY_TOPIC kullanılır.

[Tarama kayıtları](https://github.com/alpcubukcu-design/ucus-tarayici/actions) · [Fiyat geçmişi](data/history.csv) · [Son oluşturulan grafik](data/rotalar.png)
