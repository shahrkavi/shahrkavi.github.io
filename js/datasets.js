/**
 * Shahrkavi - Dataset Tab Module
 * Minimal single-select dataset browser with recent-history support.
 */

const DatasetsModule = (() => {
    // Flat list of available datasets
    const DATASETS = [
        { id: 'L9', name: 'Landsat 9 OLI-2/TIRS-2', info: '2021-اکنون | 30 متر', category: 'Landsat' },
        { id: 'L8', name: 'Landsat 8 OLI/TIRS', info: '2013-اکنون | 30 متر', category: 'Landsat' },
        { id: 'L7', name: 'Landsat 7 ETM+', info: '1999-اکنون | 30 متر', category: 'Landsat' },
        { id: 'L5', name: 'Landsat 5 TM', info: '1984-2013 | 30 متر', category: 'Landsat' },
        { id: 'L4', name: 'Landsat 4 TM', info: '1982-1993 | 30 متر', category: 'Landsat' },
        { id: 'S2', name: 'Sentinel-2 MSI L2A', info: '2015-اکنون | 10 متر', category: 'Sentinel' },
        { id: 'S1', name: 'Sentinel-1 SAR GRD', info: '2014-اکنون | 10 متر', category: 'Sentinel' },
        { id: 'MOD', name: 'MODIS Terra Surface Reflectance', info: '2000-اکنون | 500 متر | 8 روزه', category: 'MODIS' },
        { id: 'MYD', name: 'MODIS Aqua Surface Reflectance', info: '2002-اکنون | 500 متر | 8 روزه', category: 'MODIS' },
        { id: 'MOD_LST', name: 'MODIS Land Surface Temperature', info: '2000-اکنون | ۱ کیلومتر | روزانه', category: 'MODIS' },
        { id: 'MOD_VI', name: 'MODIS Vegetation Indices', info: '2000-اکنون | ۲۵۰ متر | ۱۶ روزه', category: 'MODIS' },
        { id: 'MOD_SNOW', name: 'MODIS Snow Cover', info: '2000-اکنون | ۵۰۰ متر | روزانه', category: 'MODIS' },
        { id: 'MOD_LAI', name: 'MODIS Leaf Area Index / FPAR', info: '2002-اکنون | ۵۰۰ متر | ۸ روزه', category: 'MODIS' },
        { id: 'DEM', name: 'Copernicus DEM GLO-30', info: 'دادههای ارتفاعی | 30 متر | کل جهان', category: 'DEMs' },
        { id: 'GEH', name: 'تصاویر تاریخی Google Earth', info: 'GEHistoricalImagery | ۱۹۳۰ تا اکنون | تا زوم ۲۱ | GeoTIFF', category: 'HistSatellite' },
        { id: 'ESRI_WB', name: 'Esri World Atlas Wayback', info: 'تصاویر تاریخی Esri | ۱۹۳۰ تا اکنون | تا زوم ۲۰ | GeoTIFF', category: 'HistSatellite' },
        { id: 'GHS_POP', name: 'Global Human Settlement (GHS)', info: 'POP | جمعیت | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰', category: 'GHS' },
        { id: 'GHS_BUILT', name: 'Global Human Settlement (GHS)', info: 'BUILT | سطح ساخته‌شده | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰', category: 'GHS' },
        { id: 'GHS_BUILT_V', name: 'Global Human Settlement (GHS)', info: 'BUILT_V | حجم ساخته‌شده | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰', category: 'GHS' },
        { id: 'WORLDCOVER', name: 'ESA WorldCover', info: 'پوشش زمین | ۱۰ متر | ۲۰۲۰ و ۲۰۲۱', category: 'LandCover' },
        { id: 'JRC_GSW', name: 'JRC Global Surface Water', info: 'آب سطحی | فراوانی، فصلی بودن، تغییرات | ۱۹۸۴ تا ۲۰۲۰', category: 'LandCover' },
        { id: 'S5P', name: 'Sentinel-5P L2', info: 'TROPOMI | ترکیبات جوی (NO₂، SO₂، O₃، ...) | ۲۰۱۸ تا اکنون', category: 'Sentinel' },
        { id: 'OSM', name: 'OpenStreetMap', info: 'دادههای برداری | منطقه انتخابی', category: 'OSM' },
        { id: 'OVT', name: 'ساختمانهای Overture Maps', info: 'فوتپرینت ساختمانها | ارتفاع | کل جهان | جستجوی اول چند دقیقه', category: 'OSM' },
        { id: 'WTH', name: 'ایستگاههای هواشناسی', info: 'داده‌های روزانه | ایستگاه‌های منطقه انتخابی', category: 'هواشناسی' },
        { id: 'USGS_EQ', name: 'زمین‌لرزه‌های USGS', info: 'سری زمانی تاریخی | کاتالوگ زلزله آمریکا', category: 'سری زمانی' },
        { id: 'TRAFFIC_COUNTER', name: 'شمارنده‌های ترافیکی', info: 'نقاط مکانی | رکوردهای روزانه و ساعتی ترافیک', category: 'سری زمانی' },
    ];

    // Families that expose cloud-cover metadata (per-planetary-computer)
    const CLOUD_CAPABLE = new Set(['L4', 'L5', 'L7', 'L8', 'L9', 'S2']);

    // Datasets that skip the query step and use a specialized flow
    const SKIPS_QUERY = new Set(['DEM', 'OVT']);
    const RECENT_DATASETS_KEY = 'shahrkavi.recentDatasets.v1';
    const MAX_RECENT_DATASETS = 5;

    const CATEGORY_META = {
        Landsat: { label: 'لندست', icon: 'bi-globe-americas' },
        Sentinel: { label: 'سنتینل', icon: 'bi-satellite' },
        MODIS: { label: 'مودیس', icon: 'bi-circle-half' },
        DEMs: { label: 'مدل‌های ارتفاعی', icon: 'bi-layers' },
        GHS: { label: 'Global Human Settlement', icon: 'bi-buildings' },
        LandCover: { label: 'پوشش زمین و آب', icon: 'bi-map' },
        HistSatellite: { label: 'تصاویر ماهواره‌ای تاریخی', icon: 'bi-clock-history' },
        OSM: { label: 'داده‌های برداری', icon: 'bi-signpost-2' },
        هواشناسی: { label: 'هواشناسی', icon: 'bi-cloud-sun' },
    };

    // Bands available per satellite
    const BANDS_BY_SATELLITE = {
        'L9': ['blue', 'green', 'red', 'nir08', 'swir16', 'swir22', 'coastal', 'lwir11'],
        'L8': ['blue', 'green', 'red', 'nir08', 'swir16', 'swir22', 'coastal', 'lwir11'],
        'L7': ['blue', 'green', 'red', 'nir08', 'swir16', 'swir22', 'lwir'],
        'L5': ['blue', 'green', 'red', 'nir08', 'swir16', 'swir22'],
        'L4': ['blue', 'green', 'red', 'nir08', 'swir16', 'swir22'],
        'S2': ['coastal', 'blue', 'green', 'red', 'rededge1', 'rededge2', 'rededge3', 'nir', 'nir08', 'nir09', 'swir16', 'swir22', 'scl'],
        'S1': ['vv', 'vh'],
        'MOD': ['red', 'green', 'blue', 'nir', 'swir16', 'swir22'],
        'MYD': ['red', 'green', 'blue', 'nir', 'swir16', 'swir22'],
        'MOD_LST': ['lst_day', 'lst_night', 'emis_31', 'emis_32'],
        'MOD_VI': ['ndvi', 'evi', 'red_ref', 'nir_ref', 'blue_ref', 'mir_ref'],
        'MOD_SNOW': ['ndsi_snow_cover', 'snow_albedo', 'ndsi'],
        'MOD_LAI': ['lai', 'fpar'],
        'DEM': ['dem'],
        'GEH': [],
        'ESRI_WB': [],
        'GHS_POP': ['pop'],
        'GHS_BUILT': ['built'],
        'GHS_BUILT_V': ['built_v'],
        'WORLDCOVER': ['map'],
        'JRC_GSW': ['occurrence', 'recurrence', 'seasonality', 'change', 'extent', 'transitions'],
        'S5P': ['no2', 'so2', 'o3', 'o3-tcl', 'co', 'hcho', 'ch4', 'cloud', 'aer-ai'],
        'OSM': [],
        'OVT': [],
        'WTH': [],
        'USGS_EQ': [],
    };

    const BAND_LABELS = {
        'blue': 'آبی (Blue)',
        'green': 'سبز (Green)',
        'red': 'قرمز (Red)',
        'nir': 'مادون قرمز نزدیک (NIR)',
        'nir08': 'مادون قرمز نزدیک (NIR)',
        'nir09': 'مادون قرمز نزدیک باریک (NIR narrow)',
        'swir16': 'مادون قرمز کوتاه 1 (SWIR-1)',
        'swir22': 'مادون قرمز کوتاه 2 (SWIR-2)',
        'coastal': 'ساحلی (Coastal)',
        'rededge1': 'رد-لبه 1 (Red-edge 1)',
        'rededge2': 'رد-لبه 2 (Red-edge 2)',
        'rededge3': 'رد-لبه 3 (Red-edge 3)',
        'scl': 'طبقهبندی صحنه (SCL)',
        'lwir11': 'حرارتی (Thermal)',
        'lwir': 'حرارتی (Thermal)',
        'vv': 'VV (پلارایزاسیون عمودی)',
        'vh': 'VH (پلارایزاسیون متقاطع)',
        'dem': 'ارتفاع (Elevation)',
        'pop': 'جمعیت (POP)',
        'built': 'سطح ساخته‌شده (BUILT)',
        'built_v': 'حجم ساخته‌شده (BUILT_V)',
        'lst_day': 'دما روز (LST Day)',
        'lst_night': 'دما شب (LST Night)',
        'emis_31': 'امیتنس باند 31',
        'emis_32': 'امیتنس باند 32',
        'ndvi': 'شاخص پوشش گیاهی (NDVI)',
        'evi': 'شاخص پوشش گیاهی بهبودیافته (EVI)',
        'red_ref': 'بازتاب قرمز (Red Reflectance)',
        'nir_ref': 'بازتاب مادون قرمز (NIR Reflectance)',
        'blue_ref': 'بازتاب آبی (Blue Reflectance)',
        'mir_ref': 'بازتاب مادون قرمز میانی (MIR Reflectance)',
        'ndsi_snow_cover': 'پوشش برف (NDSI Snow Cover)',
        'snow_albedo': ' albido برف (Snow Albedo)',
        'ndsi': 'شاخص برف (NDSI)',
        'lai': 'شاخص سطح برگ (LAI)',
        'fpar': 'کسر تابش فتوسنتزی (FPAR)',
        'map': 'پوشش زمین (Land Cover)',
        'occurrence': 'فراوانی آب (Occurrence)',
        'recurrence': 'بازگشت آب (Recurrence)',
        'seasonality': 'فصلی بودن (Seasonality)',
        'change': 'شدت تغییر (Change)',
        'extent': 'حداکثر گستره آب (Max Extent)',
        'transitions': 'گذارها (Transitions)',
        'no2': 'دی‌اکسید نیتروژن (NO₂)',
        'so2': 'دی‌اکسید گوگرد (SO₂)',
        'o3': 'ازن کل (O₃)',
        'o3-tcl': 'ازن تروپوسفری (O₃ TCL)',
        'co': 'مونوکسید کربن (CO)',
        'hcho': 'فرمالدهید (HCHO)',
        'ch4': 'متان (CH₄)',
        'cloud': 'ابر (Cloud Fraction)',
        'aer-ai': 'شاخص اروسول (Aerosol Index)',
        'nitrogendioxide_tropospheric_column': 'ستون تروپوسفری NO₂',
        'nitrogendioxide_total_column': 'ستون کل NO₂',
        'sulfurdioxide_total_vertical_column': 'ستون کل SO₂',
        'ozone_total_vertical_column': 'ستون کل O₃',
        'ozone_tropospheric_vertical_column': 'ستون تروپوسفری O₃',
        'carbonmonoxide_total_column': 'ستون کل CO',
        'carbonmonoxide_total_column_precision': 'دقت ستون CO',
        'formaldehyde_tropospheric_vertical_column': 'ستون تروپوسفری HCHO',
        'methane_mixing_ratio': 'نسبت اختلاط CH₄',
        'cloud_fraction': 'کسر ابر',
        'cloud_albedo': 'آلبدوی ابر',
        'cloud_top_pressure': 'فشار بالای ابر',
        'absorbing_aerosol_index': 'شاخص اروسول جذبی',
        'qa_value': 'کیفیت پیکسل (QA)',
    };

    let openCategoryId = null;
    let openSubcategoryId = null;
    let searchQuery = '';
    let renderingTree = false;

    function readRecentDatasetIds() {
        try {
            const stored = JSON.parse(localStorage.getItem(RECENT_DATASETS_KEY) || '[]');
            if (!Array.isArray(stored)) return [];
            const validIds = new Set(DATASETS.map(ds => ds.id));
            return stored.filter((id, index) => validIds.has(id) && stored.indexOf(id) === index)
                .slice(0, MAX_RECENT_DATASETS);
        } catch (e) {
            return [];
        }
    }

    function rememberDataset(datasetId) {
        if (!DATASETS.some(ds => ds.id === datasetId)) return;
        const recent = [datasetId, ...readRecentDatasetIds().filter(id => id !== datasetId)]
            .slice(0, MAX_RECENT_DATASETS);
        try {
            localStorage.setItem(RECENT_DATASETS_KEY, JSON.stringify(recent));
        } catch (e) { /* local storage may be unavailable */ }
    }

    function datasetChildren(categoryName) {
        return DATASETS.filter(ds => ds.category === categoryName)
            .map(ds => ({ id: ds.id, name: ds.name, info: ds.info }));
    }

    function buildDatasetGroups() {
        const recentIds = readRecentDatasetIds();
        const groups = [{
            id: 'main-recent',
            name: 'انتخاب‌های اخیر',
            categoryName: 'recent',
            categoryIcon: 'bi-clock-history',
            recentCategory: true,
            children: recentIds.map(id => {
                const ds = DATASETS.find(item => item.id === id);
                return { id: ds.id, name: ds.name, info: ds.info };
            }),
            subcategories: false,
        }];

        groups.push(
            {
                id: 'main-raster',
                name: 'داده‌های رستری',
                categoryIcon: 'bi-grid-1x2',
                children: [
                    { id: 'sub-landsat', name: 'لندست', categoryIcon: 'bi-globe-americas', children: datasetChildren('Landsat') },
                    { id: 'sub-sentinel', name: 'سنتینل', categoryIcon: 'bi-satellite', children: datasetChildren('Sentinel') },
                    { id: 'sub-modis', name: 'مودیس', categoryIcon: 'bi-circle-half', children: datasetChildren('MODIS') },
                    { id: 'sub-dem', name: 'مدل‌های ارتفاعی', categoryIcon: 'bi-layers', children: datasetChildren('DEMs') },
                    {
                        id: 'sub-hist-sat',
                        name: 'تصاویر ماهواره‌ای تاریخی',
                        categoryIcon: 'bi-clock-history',
                        children: datasetChildren('HistSatellite'),
                    },
                    {
                        id: 'sub-ghs',
                        name: 'Global Human Settlement',
                        categoryIcon: 'bi-buildings',
                        children: [
                            { id: 'GHS_POP', name: 'POP', info: 'جمعیت | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰' },
                            { id: 'GHS_BUILT', name: 'BUILT', info: 'سطح ساخته‌شده | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰' },
                            { id: 'GHS_BUILT_V', name: 'BUILT_V', info: 'حجم ساخته‌شده | ۱۰۰ متر | ۱۹۷۵ تا ۲۰۳۰' },
                        ],
                    },
                    {
                        id: 'sub-landcover',
                        name: 'پوشش زمین و آب',
                        categoryIcon: 'bi-map',
                        children: datasetChildren('LandCover'),
                    },
                ],
                subcategories: true,
            },
            {
                id: 'main-vector',
                name: 'داده‌های برداری',
                categoryIcon: 'bi-bezier2',
                children: datasetChildren('OSM'),
                subcategories: false,
            },
            {
                id: 'main-timeseries',
                name: 'داده‌های سری زمانی',
                categoryIcon: 'bi-graph-up-arrow',
                children: [...datasetChildren('هواشناسی'), ...datasetChildren('سری زمانی')],
                subcategories: false,
            }
        );

        return groups;
    }

    function renderDatasetTree(restoreSearchFocus = false) {
        const container = document.getElementById('datasetList');
        if (!container) return;

        const groups = buildDatasetGroups();
        if (!openCategoryId || !groups.some(group => group.id === openCategoryId)) {
            openCategoryId = groups.find(group => group.id === 'main-recent')?.id || null;
        }

        const query = searchQuery.trim().toLocaleLowerCase();
        const matchesDataset = dataset => `${dataset.name} ${dataset.info}`.toLocaleLowerCase().includes(query);
        const groupNameMatches = group => Boolean(query && group.name.toLocaleLowerCase().includes(query));
        const groupMatches = group => !query || groupNameMatches(group)
            || group.children.some(child => child.name.toLocaleLowerCase().includes(query)
                || (child.children || []).some(matchesDataset));
        const matchingGroups = groups.filter(groupMatches);
        if (query && !matchingGroups.some(group => group.id === openCategoryId)) {
            openCategoryId = matchingGroups[0]?.id || null;
        }

        renderingTree = true;
        container.innerHTML = '';

        const searchWrapper = document.createElement('div');
        searchWrapper.className = 'dataset-list-search';
        const searchInput = document.createElement('input');
        searchInput.type = 'search';
        searchInput.className = 'treeview-search-input form-control';
        searchInput.placeholder = 'جستجوی نام دیتاست...';
        searchInput.value = searchQuery;
        searchInput.setAttribute('aria-label', 'جستجوی دیتاست');
        const clearSearch = document.createElement('button');
        clearSearch.type = 'button';
        clearSearch.className = 'treeview-search-clear';
        clearSearch.innerHTML = '<i class="bi bi-x"></i>';
        clearSearch.title = 'پاک کردن جستجو';
        clearSearch.hidden = !searchQuery;
        searchWrapper.append(searchInput, clearSearch);
        container.appendChild(searchWrapper);

        const list = document.createElement('div');
        list.className = 'dataset-category-list';
        container.appendChild(list);

        if (matchingGroups.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'dataset-list-empty';
            empty.innerHTML = '<i class="bi bi-search"></i><span>دیتاستی با این نام پیدا نشد.</span>';
            list.appendChild(empty);
        }

        matchingGroups.forEach(group => {
            const categoryElement = document.createElement('section');
            categoryElement.className = 'dataset-category-row';
            categoryElement.dataset.categoryId = group.id;
            const isOpen = query ? true : group.id === openCategoryId;
            if (isOpen) categoryElement.classList.add('is-open');

            const categoryButton = document.createElement('button');
            categoryButton.type = 'button';
            categoryButton.className = 'dataset-category-toggle';
            categoryButton.setAttribute('aria-expanded', String(isOpen));
            categoryButton.innerHTML = `
                <i class="bi ${group.categoryIcon}"></i>
                <span>${group.name}</span>
                <small>${toPersianNum(group.children.reduce((count, child) => count + (child.children ? child.children.length : 1), 0))}</small>
                <i class="bi bi-chevron-down dataset-category-chevron"></i>
            `;
            categoryButton.addEventListener('click', () => {
                openCategoryId = openCategoryId === group.id ? null : group.id;
                openSubcategoryId = null;
                renderDatasetTree(true);
            });
            categoryElement.appendChild(categoryButton);

            const datasetList = document.createElement('div');
            datasetList.className = 'dataset-category-children';
            datasetList.hidden = !isOpen;
            if (group.subcategories) {
                group.children.filter(subcategory => !query || groupNameMatches(group)
                    || subcategory.name.toLocaleLowerCase().includes(query)
                    || subcategory.children.some(matchesDataset)).forEach(subcategory => {
                    const subElement = document.createElement('div');
                    subElement.className = 'dataset-subcategory-row';
                    const subNameMatches = Boolean(query && subcategory.name.toLocaleLowerCase().includes(query));
                    const subOpen = query
                        ? groupNameMatches(group) || subNameMatches || subcategory.children.some(matchesDataset)
                        : isOpen && subcategory.id === openSubcategoryId;
                    if (subOpen) subElement.classList.add('is-open');
                    const subButton = document.createElement('button');
                    subButton.type = 'button';
                    subButton.className = 'dataset-subcategory-toggle';
                    subButton.setAttribute('aria-expanded', String(subOpen));
                    subButton.innerHTML = `<i class="bi ${subcategory.categoryIcon}"></i><span>${subcategory.name}</span><small>${toPersianNum(subcategory.children.length)}</small><i class="bi bi-chevron-down"></i>`;
                    subButton.addEventListener('click', () => {
                        openCategoryId = group.id;
                        openSubcategoryId = openSubcategoryId === subcategory.id ? null : subcategory.id;
                        renderDatasetTree(true);
                    });
                    subElement.appendChild(subButton);
                    const subDatasetList = document.createElement('div');
                    subDatasetList.className = 'dataset-subcategory-children';
                    subDatasetList.hidden = !subOpen;
                    subcategory.children.filter(dataset => !query || groupNameMatches(group) || subNameMatches || matchesDataset(dataset))
                        .forEach(dataset => appendDatasetOption(subDatasetList, dataset));
                    subElement.appendChild(subDatasetList);
                    datasetList.appendChild(subElement);
                });
            } else {
                const visibleDatasets = group.children.filter(dataset => !query || matchesDataset(dataset));
                if (visibleDatasets.length === 0) {
                    const empty = document.createElement('div');
                    empty.className = 'dataset-subcategory-empty';
                    empty.textContent = group.id === 'main-recent'
                        ? 'هنوز دیتاستی انتخاب نشده است.'
                        : 'موردی برای نمایش وجود ندارد.';
                    datasetList.appendChild(empty);
                }
                visibleDatasets.forEach(dataset => {
                    appendDatasetOption(datasetList, dataset);
                });
            }
            categoryElement.appendChild(datasetList);
            list.appendChild(categoryElement);
        });

        function appendDatasetOption(parent, dataset) {
            const datasetButton = document.createElement('button');
            datasetButton.type = 'button';
            datasetButton.className = 'dataset-option';
            datasetButton.dataset.datasetId = dataset.id;
            datasetButton.setAttribute('aria-pressed', String(AppState.searchCriteria.dataset === dataset.id));
            if (AppState.searchCriteria.dataset === dataset.id) datasetButton.classList.add('is-selected');
            datasetButton.innerHTML = `
                <span class="dataset-option-radio"><i class="bi bi-check"></i></span>
                <span class="dataset-option-copy">
                    <strong>${dataset.name}</strong>
                    <small>${dataset.info}</small>
                </span>
            `;
            datasetButton.addEventListener('click', () => selectDataset(dataset.id));
            parent.appendChild(datasetButton);
        }

        searchInput.addEventListener('input', event => {
            searchQuery = event.target.value;
            renderDatasetTree(true);
        });
        clearSearch.addEventListener('click', () => {
            searchQuery = '';
            renderDatasetTree(true);
        });

        renderingTree = false;
        if (restoreSearchFocus) {
            searchInput.focus();
            searchInput.setSelectionRange(searchInput.value.length, searchInput.value.length);
        }
    }

    function init() {
        const listContainer = document.getElementById('datasetList');
        if (!listContainer) return;

        renderDatasetTree();

        // Set initial selection
        const initialId = AppState.searchCriteria.dataset || null;
        if (initialId) {
            selectDataset(initialId);
        }

        console.log('Datasets module initialized');
    }

    function selectDataset(datasetId) {
        AppState.searchCriteria.dataset = datasetId;
        rememberDataset(datasetId);

        // Update tree selection (only if not already selected to avoid loop)
        if (!renderingTree) renderDatasetTree();

        // Update query parameter visibility
        updateQueryParamsForDataset(datasetId);

        const selected = DATASETS.find(d => d.id === datasetId);

        // Update the selected dataset card so the next action is obvious.
        const card = document.getElementById('datasetSelectionCard');
        if (card) {
            const empty = card.querySelector('.dataset-selection-empty');
            const filled = card.querySelector('.dataset-selection-filled');
            if (empty) empty.classList.add('d-none');
            if (filled) filled.classList.remove('d-none');
            const name = document.getElementById('datasetSelectionName');
            const info = document.getElementById('datasetSelectionInfo');
            if (name) name.textContent = selected ? selected.name : datasetId;
            if (info) info.textContent = selected ? selected.info : '';
            const icon = document.getElementById('datasetSelectionIcon');
            if (icon) icon.innerHTML = `<i class="bi ${datasetId === 'OVT' ? 'bi-buildings' : datasetId === 'DEM' ? 'bi-layers' : 'bi-database'}"></i>`;
        }

        // Update the next button label for datasets that skip the query step
        const nextBtn = document.querySelector('.btn-next[data-next-step="3"]');
        if (nextBtn) {
            nextBtn.disabled = false;
            if (datasetId === 'OVT') {
                nextBtn.innerHTML = 'ادامه به پردازش <i class="bi bi-arrow-left"></i>';
            } else if (datasetId === 'DEM') {
                nextBtn.innerHTML = 'ادامه به نتایج <i class="bi bi-arrow-left"></i>';
            } else if (SKIPS_QUERY.has(datasetId)) {
                nextBtn.innerHTML = 'ادامه <i class="bi bi-chevron-left"></i>';
            } else {
                nextBtn.innerHTML = 'ادامه به پارامترها <i class="bi bi-arrow-left"></i>';
            }
        }

        // Update summary
        setSummaryDataset(datasetId, selected ? selected.name : datasetId);

        EventBus.emit('dataset:changed', datasetId);
    }

    function clearDatasetSelection() {
        AppState.searchCriteria.dataset = null;
        updateQueryParamsForDataset(null);

        const card = document.getElementById('datasetSelectionCard');
        if (card) {
            card.querySelector('.dataset-selection-empty')?.classList.remove('d-none');
            card.querySelector('.dataset-selection-filled')?.classList.add('d-none');
        }

        const nextBtn = document.querySelector('.btn-next[data-next-step="3"]');
        if (nextBtn) {
            nextBtn.disabled = true;
            nextBtn.innerHTML = 'انتخاب منبع <i class="bi bi-arrow-left"></i>';
        }
        setSummaryDataset(null);
        EventBus.emit('dataset:changed', null);
    }

    /**
     * Show/hide query parameters that are relevant for this dataset.
     */
    function updateQueryParamsForDataset(datasetId) {
        const cloudSection = document.getElementById('cloudCoverSection');
        const cloudNote = document.getElementById('cloudCoverNote');
        const dateSection = document.getElementById('dateRangeSection');
        const osmSection = document.getElementById('osmTagSection');
        const earthquakeSection = document.getElementById('earthquakeSection');
        const ghsSection = document.getElementById('ghsYearSection');
        const gehSection = document.getElementById('gehSection');
        const trafficResSection = document.getElementById('trafficResolutionSection');
        const s5pSection = document.getElementById('s5pProductSection');
        const worldcoverSection = document.getElementById('worldcoverYearSection');
        const jrcLayerSection = document.getElementById('jrcLayerSection');
        if (!cloudSection) return;

        if (!datasetId) {
            cloudSection.style.display = 'none';
            if (cloudNote) cloudNote.style.display = 'none';
            if (dateSection) dateSection.style.display = 'none';
            if (osmSection) osmSection.style.display = 'none';
            if (earthquakeSection) earthquakeSection.style.display = 'none';
            if (ghsSection) ghsSection.style.display = 'none';
            if (gehSection) gehSection.style.display = 'none';
            if (trafficResSection) trafficResSection.style.display = 'none';
            if (s5pSection) s5pSection.style.display = 'none';
            if (worldcoverSection) worldcoverSection.style.display = 'none';
            if (jrcLayerSection) jrcLayerSection.style.display = 'none';
            return;
        }

        const isOsm = datasetId === 'OSM';
        const isWeather = datasetId === 'WTH';
        const isDem = datasetId === 'DEM';
        const isOvt = datasetId === 'OVT';
        const isEarthquake = datasetId === 'USGS_EQ';
        const isTraffic = datasetId === 'TRAFFIC_COUNTER';
        const isGhs = datasetId?.startsWith('GHS_');
        const isGeh = datasetId === 'GEH' || datasetId === 'ESRI_WB';
        const isS5p = datasetId === 'S5P';
        const isWorldcover = datasetId === 'WORLDCOVER';
        const isJrc = datasetId === 'JRC_GSW';
        const isStaticRaster = isGhs || isWorldcover || isJrc;
        if (isEarthquake && typeof JalaliDatePicker !== 'undefined') {
            JalaliDatePicker.clear();
            JalaliDatePicker.showRecentMonths();
        }
        if (isTraffic && typeof JalaliDatePicker !== 'undefined') {
            JalaliDatePicker.setRange('2016-03-20', '2026-07-23');
        }
        const supportsCloud = CLOUD_CAPABLE.has(datasetId);

        const noCloud = isOsm || isWeather || isDem || isStaticRaster || isOvt || isEarthquake || isGeh || isTraffic || isS5p;
        cloudSection.style.display = noCloud ? 'none' : (supportsCloud ? 'block' : 'none');
        if (cloudNote) {
            cloudNote.style.display = noCloud ? 'none' : (supportsCloud ? 'none' : 'block');
        }
        if (dateSection) {
            dateSection.style.display = (isOsm || isDem || isStaticRaster || isOvt) ? 'none' : 'block';
        }
        if (osmSection) {
            osmSection.style.display = isOsm ? 'block' : 'none';
        }
        if (earthquakeSection) earthquakeSection.style.display = isEarthquake ? 'block' : 'none';
        if (ghsSection) ghsSection.style.display = isGhs ? 'block' : 'none';
        if (gehSection) gehSection.style.display = isGeh ? 'block' : 'none';
        if (trafficResSection) trafficResSection.style.display = isTraffic ? 'block' : 'none';
        if (s5pSection) s5pSection.style.display = isS5p ? 'block' : 'none';
        if (worldcoverSection) worldcoverSection.style.display = isWorldcover ? 'block' : 'none';
        if (jrcLayerSection) jrcLayerSection.style.display = isJrc ? 'block' : 'none';
        if (isGhs && typeof SearchModule !== 'undefined' && SearchModule.loadGhsYears) SearchModule.loadGhsYears();
    }

    function supportsCloud(datasetId) {
        return CLOUD_CAPABLE.has(datasetId);
    }

    function skipsQuery(datasetId) {
        return SKIPS_QUERY.has(datasetId);
    }

    function getSelectedDataset() {
        return AppState.searchCriteria.dataset;
    }

    function getSelectedBands() {
        return AppState.searchCriteria.bands || [];
    }

    return {
        init,
        getSelectedDataset,
        getSelectedBands,
        selectDataset,
        supportsCloud,
        skipsQuery,
        DATASETS,
        BANDS_BY_SATELLITE,
        BAND_LABELS,
    };
})();

// Auto-initialize
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', DatasetsModule.init);
} else {
    DatasetsModule.init();
}
