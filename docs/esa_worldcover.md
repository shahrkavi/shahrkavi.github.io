# ESA WorldCover — نقشه پوشش زمین ۱۰ متری

نقشه جهانی پوشش زمین با تفکیک ۱۰ متر برای سال‌های **۲۰۲۰ (v100)** و **۲۰۲۱ (v200)**، تولید آژانس فضایی اروپا (ESA) بر پایه ترکیب داده‌های **Sentinel-1** (رادار) و **Sentinel-2** (اپتیکی).

- **منبع:** [ESA WorldCover](https://esa-worldcover.org/)
- **دسترسی:** Microsoft Planetary Computer — STAC collection `esa-worldcover`
- **فرمت:** Cloud-Optimized GeoTIFF (COG)
- **دسته‌بندی:** ۱۱ کلاس LCCS سازمان خواربار و کشاورزی ملل متحد (FAO)
- **گواهی:** CC-BY-4.0

> توجه: نقشه‌های ۲۰۲۰ و ۲۰۲۱ با دو نسخه متفاوت الگوریتم تولید شده‌اند؛ تفاوت‌ها لزوماً نشان‌دهنده تغییر واقعی پوشش زمین نیستند.

## کلاس‌های پوشش زمین

| مقدار | کلاس | رنگ |
|------|------|-----|
| 10 | پوشش درختی (Tree cover) | سبز تیره |
| 20 | بوته‌زار (Shrubland) | زرد-نارنجی |
| 30 | مرتع (Grassland) | زرد روشن |
| 40 | زمین کشاورزی (Cropland) | بنفش روشن |
| 50 | ساخت‌وساز (Built-up) | قرمز |
| 60 | زمین بایر (Bare / sparse vegetation) | خاکستری |
| 70 | برف و یخ (Snow and ice) | سفید |
| 80 | آب دائمی (Permanent water bodies) | آبی |
| 90 | تالاب علفی (Herbaceous wetland) | فیروزه‌ای |
| 95 | جنگل حرا (Mangroves) | سبز روشن |
| 100 | خزه و گلسنگ (Moss and lichen) | کرم |

## استفاده در شهرکاوی

در تب «منبع» دیتاست **ESA WorldCover** را انتخاب کنید، سال‌های مورد نظر را در تب «پارامترها» برگزینید و جستجو را اجرا کنید. نتایج مانند دیتاست‌های Landsat و Sentinel به صورت **صحنه‌های قابل انتخاب** با footprint روی نقشه نمایش داده می‌شوند (هر سطر = یک کاشی):

- **دانلود خام:** دکمه دانلود هر صحنه، پنجره لینک‌های دانلود مستقیم فایل‌های COG از سرورهای مایکروسافت را باز می‌کند
- **پردازش:** صحنه‌های دلخواه را انتخاب کنید و به تب «پردازش» بروید؛ با انتخاب باندها و فعال‌کردن «برش»، کاشی‌های انتخابی **ادغام** و به محدوده تب اول **برش** داده می‌شوند
- اجرای پردازش، درخواست را در **صف پردازش** قرار می‌دهد و به صفحه پردازش هدایت می‌کند

## نمونه کد پایتون

```python
# pip install pystac-client planetary-computer rasterio

from pystac_client import Client
import planetary_computer

catalog = Client.open(
    "https://planetarycomputer.microsoft.com/api/stac/v1",
    modifier=planetary_computer.sign_inplace,
)

search = catalog.search(
    collections=["esa-worldcover"],
    bbox=[51.0, 35.5, 51.6, 35.8],           # محدوده تهران
    datetime="2021-01-01T00:00:00Z/2021-12-31T23:59:59Z",
)

for item in search.items():
    print(item.id, item.properties.get("esa_worldcover:product_version"))
    print(item.assets["map"].href)            # COG نقشه پوشش زمین
```

### خواندن و برش یک کاشی با rasterio

```python
import rasterio
from rasterio.windows import from_bounds

item = next(search.items())
href = planetary_computer.sign(item.assets["map"].href)

with rasterio.open(href) as src:
    window = from_bounds(51.0, 35.5, 51.6, 35.8, transform=src.transform)
    data = src.read(1, window=window, boundless=True, fill_value=0)
    print(src.dtypes[0], src.nodata)          # uint8, nodata=0
```

## لینک‌های مفید

- [صفحه دیتاست در Planetary Computer](https://planetarycomputer.microsoft.com/dataset/esa-worldcover)
- [ESA WorldCover](https://esa-worldcover.org/en)
- [راهنمای کاربری WorldCover 2021 (PDF)](https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/docs/WorldCover_PUM_V2.0.pdf)
