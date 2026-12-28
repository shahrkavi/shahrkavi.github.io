# Sentinel-5P Level-2 — ترکیبات جوی TROPOMI

داده‌های سطح-۲ ماهواره **Sentinel-5P (S5P)** با ابزار **TROPOMI**: ستون‌های کل گازهای ردیابی از آوریل ۲۰۱۸ تاکنون. داده‌ها به فرمت **NetCDF** و به صورت **گرانول‌های عبوری (swath)** ارائه می‌شوند.

- **منبع:** [Copernicus Sentinel-5P](https://sentinels.copernicus.eu/web/sentinel/missions/sentinel-5p)
- **دسترسی:** Microsoft Planetary Computer — STAC collection `sentinel-5p-l2-netcdf`
- **بازه زمانی:** ۲۰۱۸-۰۴-۳۰ تاکنون
- **تفکیک:** حدود ۵.۵ × ۳.۵ کیلومتر

## مدل صحنه‌ها و باندها

در شهرکاوی، هر **عبور مداری ماهواره** (یک گذر کامل روی منطقه) یک **صحنه** است و محصولات گازی **باندهای** آن صحنه را می‌سازند — دقیقاً مانند باندهای یک صحنه Landsat:

| باند (محصول) | عنوان | متغیر اصلی در فایل | پوشش معمول داده |
|------|------|------|------|
| `no2` | دی‌اکسید نیتروژن (NO₂) | `nitrogendioxide_tropospheric_column` | ~۸۳٪ |
| `so2` | دی‌اکسید گوگرد (SO₂) | `sulfurdioxide_total_vertical_column` | ~۸۲٪ |
| `o3` | ازن کل (O₃) | `ozone_total_vertical_column` | ~۸۶٪ |
| `co` | مونوکسید کربن (CO) | `carbonmonoxide_total_column` | ~۵۴٪ |
| `ch4` | متان (CH₄) | `methane_mixing_ratio` | ~۱۰٪ (بازیابی SWIR روی خشکی محدود است) |
| `hcho` | فرمالدهید (HCHO) | `formaldehyde_tropospheric_vertical_column` | ~۸۲٪ |

نکات فنی:

- نام متغیرها با بررسی مستقیم فایل‌های واقعی تأیید شده است؛ برای `co` و `ch4` در صورت نبود داده از متغیرهای اصلاح‌شده (`*_corrected` / `*_bias_corrected`) استفاده می‌شود.
- اگر برای یک باند در محدوده انتخابی هیچ پیکسل معتبری وجود نداشته باشد، **فایل خالی ساخته نمی‌شود**؛ نام باند در پیام job «بدون داده» گزارش می‌شود.
- همه خروجی‌های رستری با CRS استاندارد **EPSG:4326** (به همراه transform، nodata و شرح باند) نوشته می‌شوند.
- وقتی برای یک عبور هم نسخه `OFFL` (پردازش نهایی) و هم `NRTI` (نزدیک به زمان واقعی) موجود باشد، نسخه **OFFL** ترجیح داده می‌شود.

## استفاده در شهرکاوی

دیتاست **Sentinel-5P L2** را انتخاب کنید. در تب «پارامترها» فقط **بازه زمانی** و **پوشش ابر** را تعیین کنید (پوشش ابر از داده خود گرانول‌ها محاسبه می‌شود). نتایج صحنه‌های قابل انتخاب با footprint عبور ماهواره روی نقشه هستند:

- **فیلتر نتایج ارزشمند:** صحنه‌هایی که در محدوده انتخابی شما هیچ داده معتبری ندارند نمایش داده نمی‌شوند؛ ستون ابر نیز مقدار واقعی ابر همان عبور را نشان می‌دهد
- **دانلود:** پنجره دانلود هر صحنه دقیقاً **یک ردیف برای هر باند** (مانند پنجره باندهای Landsat) نشان می‌دهد؛ فایل‌های خام NetCDF با **لینک مستقیم از سرورهای مایکروسافت** و برای صحنه‌های زنده، لینک هر بخش با بازه زمانی خودش داخل ردیف همان باند است. هر باند یک **GeoTIFF ژئومرجع‌شده** (EPSG:4326، کل صحنه — بدون برش؛ برش فقط در تب پردازش) هم دارد.
- **پردازش:** صحنه‌ها را انتخاب کنید، به تب «پردازش» بروید و **باندها (گازها)** را انتخاب کنید؛ با فعال‌کردن «برش»، داده‌های swath روی یک شبکه جغرافیایی **شبکه‌بندی، ادغام و به محدوده تب اول برش** داده می‌شوند
- اجرای پردازش، درخواست را در **صف پردازش** قرار می‌دهد و به صفحه پردازش هدایت می‌کند؛ خروجی یک GeoTIFF معتبر برای هر باند (ZIP) است

## نمونه کد پایتون

```python
# pip install pystac-client planetary-computer

from pystac_client import Client
import planetary_computer

catalog = Client.open(
    "https://planetarycomputer.microsoft.com/api/stac/v1",
    modifier=planetary_computer.sign_inplace,
)

search = catalog.search(
    collections=["sentinel-5p-l2-netcdf"],
    bbox=[51.0, 35.5, 51.6, 35.8],                      # محدوده تهران
    datetime="2024-06-01T00:00:00Z/2024-06-07T23:59:59Z",
    query={"s5p:product_name": {"eq": "no2"}},
)

for item in search.items():
    print(item.id, item.properties.get("s5p:processing_mode"))
    print(item.assets["no2"].href)   # فایل NetCDF
```

### خواندن داده با xarray

```python
# pip install xarray netcdf4
import xarray as xr
import planetary_computer

item = next(search.items())
href = planetary_computer.sign(item.assets["no2"].href)

ds = xr.open_dataset(href, group="PRODUCT")
print(ds["nitrogendioxide_tropospheric_column"])
```

## لینک‌های مفید

- [صفحه دیتاست در Planetary Computer](https://planetarycomputer.microsoft.com/dataset/sentinel-5p-l2-netcdf)
- [محصولات سطح-۲ TROPOMI](http://www.tropomi.eu/data-products/level-2-products)
- [راهنمای محصول NO₂](http://www.tropomi.eu/data-products/nitrogen-dioxide)
