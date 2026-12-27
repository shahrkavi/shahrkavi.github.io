# Sentinel-5P Level-2 — ترکیبات جوی TROPOMI

داده‌های سطح-۲ ماهواره **Sentinel-5P (S5P)** با ابزار **TROPOMI**: ستون‌های کل گازهای ردیابی و پارامترهای ابر و اروسول از آوریل ۲۰۱۸ تاکنون. این مجموعه‌ها به فرمت **NetCDF** و به صورت **گرانول‌های عبوری (swath)** ارائه می‌شوند؛ هر گرانول یک نوار تصویر با هندسه مختصاتی منحنی است.

- **منبع:** [Copernicus Sentinel-5P](https://sentinels.copernicus.eu/web/sentinel/missions/sentinel-5p)
- **دسترسی:** Microsoft Planetary Computer — STAC collection `sentinel-5p-l2-netcdf`
- **فرمت:** NetCDF (`.nc`) — بدون پیش‌نمایش تصویری در Planetary Computer
- **بازه زمانی:** ۲۰۱۸-۰۴-۳۰ تاکنون

## محصولات پشتیبانی‌شده در شهرکاوی

| کلید محصول | عنوان | توضیح |
|-----------|-------|-------|
| `no2` | دی‌اکسید نیتروژن (NO₂) | ستون کل NO₂ |
| `so2` | دی‌اکسید گوگرد (SO₂) | ستون کل SO₂ |
| `o3` | ازن کل (O₃) | ستون کل ازن |
| `o3-tcl` | ازن تروپوسفری | ستون ازن تروپوسفری |
| `co` | مونوکسید کربن (CO) | ستون کل CO |
| `hcho` | فرمالدهید (HCHO) | ستون کل HCHO |
| `ch4` | متان (CH₄) | ستون کل متان |
| `cloud` | ابر | کسر ابر، آلبدو و فشار بالای ابر |
| `aer-ai` | شاخص اروسول | شاخص اروسول فرابنفش |

محصولات کمکی ابر VIIRS/NPP (`np-bd3`, `np-bd6`, `np-bd7`) و `aer-lh` در شهرکاوی نمایش داده نمی‌شوند.

## حالت‌های پردازش

| حالت | توضیح |
|------|-------|
| `NRTI` | نزدیک به زمان واقعی (Near Real Time) |
| `OFFL` | پردازش آفلاین (Offline) — کیفیت نهایی |
| `RPRO` | پردازش مجدد (Reprocessing) |

## استفاده در شهرکاوی

دیتاست **Sentinel-5P L2** را انتخاب کنید، محصول و حالت پردازش را در تب «پارامترها» مشخص کنید و بازه زمانی را تعیین کنید. نتایج مانند دیتاست‌های Landsat و Sentinel به صورت **صحنه‌های قابل انتخاب** با footprint عبور ماهواره روی نقشه نمایش داده می‌شوند (هر سطر = یک گرانول):

- **دانلود خام:** دکمه دانلود هر صحنه، پنجره لینک مستقیم فایل NetCDF از سرورهای مایکروسافت را باز می‌کند
- **پردازش:** گرانول‌های دلخواه را انتخاب کنید و به تب «پردازش» بروید؛ با انتخاب باندها (متغیرهای محصول) و فعال‌کردن «برش»، داده‌های swath روی یک شبکه جغرافیایی **شبکه‌بندی، ادغام و به محدوده تب اول برش** داده می‌شوند
- اجرای پردازش، درخواست را در **صف پردازش** قرار می‌دهد و به صفحه پردازش هدایت می‌کند؛ خروجی یک GeoTIFF برای هر متغیر (ZIP) است

> توجه: خروجی پردازش، داده شبکه‌بندی‌شده (grid) با تفکیک حدودی ۰.۰۱ تا ۰.۰۵ درجه است؛ فایل خام NetCDF از طریق پنجره دانلود در دسترس است.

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
