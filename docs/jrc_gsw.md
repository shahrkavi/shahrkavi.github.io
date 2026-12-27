# JRC Global Surface Water — آب سطحی جهانی

نقشه جهانی آب‌های سطحی و پویایی آن‌ها در بازه **۱۹۸۴ تا ۲۰۲۰**، تولید مرکز تحقیقات مشترک کمیسیون اروپا (JRC) بر پایه تصاویر Landsat 5، 7 و 8.

- **منبع:** [Global Surface Water](https://global-surface-water.appspot.com/)
- **دسترسی:** Microsoft Planetary Computer — STAC collection `jrc-gsw`
- **فرمت:** Cloud-Optimized GeoTIFF (COG) — کاشی‌های ۱۰×۱۰ درجه
- **تفکیک:** حدود ۲۵ متر
- **استناد:** Pekel et al., Nature 540, 418-422 (2016)

## لایه‌ها

| لایه | عنوان | توضیح | مقادیر |
|------|-------|-------|--------|
| `occurrence` | فراوانی آب | دفعات حضور آب از ۱۹۸۴ تا ۲۰۲۰ | ۰ تا ۱۰۰ (درصد) |
| `recurrence` | بازگشت آب | دفعات بازگشت آب سال به سال | ۰ تا ۱۰۰ (درصد) |
| `seasonality` | فصلی بودن | تعداد ماه‌های دارای آب در سال ۲۰۲۰ | ۰ تا ۱۲ (ماه) |
| `change` | شدت تغییر | تغییر فراوانی بین دو دوره ۱۹۸۴-۱۹۹۹ و ۲۰۰۰-۲۰۲۰ | ۰ تا ۲۰۰ (۱۰۰ = بدون تغییر) |
| `extent` | حداکثر گستره | حضور آب در هر نقطه در کل دوره | ۰ یا ۱ |
| `transitions` | گذارها | تغییر وضعیت آب بین دوره‌ها | ۱ تا ۱۰ |

### کلاس‌های `transitions`

| مقدار | وضعیت |
|------|-------|
| 1 | آب دائمی |
| 2 | آب دائمی جدید |
| 3 | از‌دست‌رفتن آب دائمی |
| 4 | آب فصلی |
| 5 | آب فصلی جدید |
| 6 | از‌دست‌رفتن آب فصلی |
| 7 | فصلی به دائمی |
| 8 | دائمی به فصلی |
| 9 | آب دائمی گذرا |
| 10 | آب فصلی گذرا |

> نکته فنی: در لایه `change` مقدار ذخیره‌شده برابر «شدت تغییر + ۱۰۰» است (بازه ۰ تا ۲۰۰). مقادیر ۲۵۳/۲۵۴/۲۵۵ کلاس‌های ویژه و بدون‌داده هستند.

## استفاده در شهرکاوی

دیتاست **JRC Global Surface Water** را انتخاب کنید، لایه‌های مورد نظر را در تب «پارامترها» برگزینید و جستجو را اجرا کنید. نتایج مانند دیتاست‌های Landsat و Sentinel به صورت **صحنه‌های قابل انتخاب** با footprint روی نقشه نمایش داده می‌شوند (هر سطر = یک کاشی):

- **دانلود خام:** دکمه دانلود هر صحنه، پنجره لینک‌های دانلود مستقیم فایل‌های COG از سرورهای مایکروسافت را باز می‌کند
- **پردازش:** صحنه‌های دلخواه را انتخاب کنید و به تب «پردازش» بروید؛ با انتخاب باندها (لایه‌ها) و فعال‌کردن «برش»، کاشی‌های انتخابی **ادغام** و به محدوده تب اول **برش** داده می‌شوند
- اجرای پردازش، درخواست را در **صف پردازش** قرار می‌دهد و به صفحه پردازش هدایت می‌کند؛ خروجی یک GeoTIFF برای هر لایه (ZIP) است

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
    collections=["jrc-gsw"],
    bbox=[51.0, 35.5, 51.6, 35.8],
)

item = next(search.items())
print(item.id)  # مثال: 50E_30Nv1_3_2020

occurrence_href = planetary_computer.sign(item.assets["occurrence"].href)
print(occurrence_href)
```

### محاسبه درصد آب داخل یک محدوده

```python
import numpy as np
import rasterio
from rasterio.windows import from_bounds

with rasterio.open(occurrence_href) as src:
    window = from_bounds(51.0, 35.5, 51.6, 35.8, transform=src.transform)
    occ = src.read(1, window=window, boundless=True, fill_value=255)

valid = occ[occ != 255]
print("میانگین فراوانی آب:", np.mean(valid) if valid.size else "داده‌ای نیست")
```

## لینک‌های مفید

- [صفحه دیتاست در Planetary Computer](https://planetarycomputer.microsoft.com/dataset/jrc-gsw)
- [Global Surface Water (JRC)](https://global-surface-water.appspot.com/)
- [راهنمای کاربری داده‌ها (PDF)](https://storage.cloud.google.com/global-surface-water/downloads_ancillary/DataUsersGuidev2020.pdf)
