import openpyxl
import re
import datetime

# =========================================================================
# 核心 VBA 函数 1: GET_DOOR_ADDRESS 完美复刻
# =========================================================================
def get_door_address(txt):
    if txt is None or str(txt).strip() == "":
        return ""
    
    raw_str = str(txt)
    
    # 预编译正则 (等同于 VBA 中的 Static)
    and_reg = re.compile(r'\band\b', re.I)
    reg_space = re.compile(r'\s+')
    multi_num_reg = re.compile(r'\b\d{1,5}(?:st|nd|rd|th|[A-Za-z]{1,2}|\s+sf)?\b', re.I)
    door_reg = re.compile(r'^(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})+)(?:\s+(.+))?$')
    single_door_reg = re.compile(r'\b\d+[A-Za-z]{0,2}\b')
    
    # 白名单与叹息之墙
    raw_str = re.sub(r'(?i)\b979\s+Story\b', '979 WHITELISTSTORY', raw_str)
    raw_str = raw_str.replace('\n', ' ; ').replace('\r', ' ; ').replace('|', ' ; ')
    
    # 防误杀护城河
    raw_str = re.sub(r'(?i)\b(?:Project|Job|Location)\b\s*(?:No\b|Num\b|Number\b|#)?\.?\s*[:：\-]?\s*(?=\d+\s+[A-Za-z0-9])', ' ', raw_str)
    
    # Phase -1: 顶级护城河
    patterns_phase_minus_1 = [
        r'\b\d+/\d+(?:\s*[\'"]|\s*in\b|\s*inch(es)?\b)?',
        r'\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b',
        r'\b\d+\.\d+\b',
        r'\$\s*\d+(?:\.\d+)?\b',
        r'(?i)\b(?:Invoice|Inv|PO|Job|Estimate|Quote|Project|Order|Ticket)\b\s*(?:No\b|Num\b|Number\b|#)?\.?\s*[:：\.\-]?\s*[A-Za-z0-9-]+',
        r'(?i)\bPayment\s+application\s+\d+\b',
        r'(?i)\b(?:Plumbing|HVAC|Electrical|Windows|Doors|Insulation|Roof|Counters|Paint|Framing|MEP|locks|Sub\s*Total|Tax|Total|Mileage|Amount|Balance|Due|Payment|Paid|Fee|Cost|Price)\b\s*[:=\-]?\s*\$?\s*\d+(?:\.\d+)?\b',
        r'(?:每天|每小时|共|合计|共计|总计|总价|总数|总额|支票|工资|还剩|剩余|已付|未付|预付|尾款|定金|押金|转账|付款|金额|余款|全款)\s*[:：]?\s*\d+(?:\.\d+)?',
        r'\b(?:Page|Pages|pg|pgs)\b\s*\d+(?:\s*-\s*\d+)?\b',
        r'\b\d{1,2}\s*[\.\)]\s+',
        r'\b\d+(?:\.\d+)?\s*(?:\+|-)\s*\d+(?:\.\d+)?\s*=\s*\d+(?:\.\d+)?\b',
        r'(?i)\b(?:January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|July|Jul|August|Aug|September|Sep|October|Oct|November|Nov|December|Dec)\b\s*(?:and\s+|or\s+|,\s*)?\d{4}\b',
        r'\b\d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{2,4}\b',
        r'(?i)\b\d+(?:\.\d+)?[KkMmBb]\b',
        r'(?i)(?:\b|\s)\d+(?:st|nd|rd|th)\s+(?:Payment|Installment|Phase|Stage|Bill|Invoice|Draw|ADU|SFH|SFR|Unit)\b',
        r'(?i)\b(?:Revision|Rev|Version|Ver|Model|Type|Option)\b\s*\.?\s*\d+\b',
        r'(?i)(?:\b|\s)\d+\s*\+\s*(?:ADU|SFR|SFH|Unit|Lot|Bed|Bath|Room)s?\b',
        r'(?i)(?:\b|\s)\d+[- \s]*plex\b',
        r'(?i)(?:\b|\s)\d+\s+mail\s*box\b',
        r'(?i)\b(?:Level|Tier|Grade|Phase|Stage|Step|Class|Parcel|Tract)\b\s*\d+\b',
        r'(?:\s|^)\d{2,4}\s*年\s*\d{1,2}\s*月(?:份)?',
        r'(?:\s|^)\d{1,2}\s*月(?:份)?',
        r'(?:\s|^)\d{4}\s*年'
    ]
    for p in patterns_phase_minus_1:
        raw_str = re.sub(p, ' ', raw_str)
        
    raw_str = re.sub(r'\b\d+(?:\.\d+)?\s*(?:\(|（)\s*(?:其中|包含|含|扣除|预留)', ' ( ', raw_str)
    raw_str = re.sub(r'(?i)\bSF[- \s]*\d+[sS]\b', ' SF ', raw_str)
    
    # 预处理连词
    s = raw_str.replace('（', ' , ').replace('）', ' , ').replace('(', ' , ').replace(')', ' , ')
    s = s.replace('，', ' , ').replace(',', ' , ').replace('、', ' , ').replace('&', ' & ').replace('工程尾款', ' , ')
    s = and_reg.sub(' , ', s)
    s = " " + s.replace('_', ' ') + " "
    
    # 第 0 阶段
    patterns_phase_0 = [
        r'(?i)(?:\b|\s)\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?\s*(?:天|月|日|周|年|day|days|wk|wks|week|weeks|month|months|mon|mons|hr|hrs|hour|hours)(?:$|\s|[^\w])',
        r'(?i)\bAPN\b\s*[:：]?\s*[A-Za-z0-9-]+',
        r'(?i)\b(?:New\s+)?\d+[- \s]*Story(?:\s*SFR|\s*SFH)?\b',
        r'(?i)\b(?:Create\s+)?\d+\s+New\s+(?:SFR|ADU|SFH)(?:\'s|s)?\b',
        r'(?i)\b(?:SFR|SFH|ADU)\b',
        r'(?i)\bModel\b\s*\d+\b',
        r'(?i)\b\d+[- \s]*(?:Units?|Lots?)\b(?!\s*\d)',
        r'(?:\b|\s)\d+(?:\.\d+)?\s*%',
        r'(?i)\bAC\b',
        r'(?i)https?://[^\s]+',
        r'(?i)\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b',
        r'\b\d{3}[-\.\s]?\d{3}[-\.\s]?\d{4}\b',
        r'\b\d{7,}\b',
        r'(?:^|\s)(?:o|O|\?|·|\-)\s+'
    ]
    for p in patterns_phase_0:
        s = re.sub(p, ' ', s)
    s = s.replace('Mini Split', ' ')
    s = re.sub(r'(?i)\b(\d{3,5})(?!(?:st|nd|rd|th)\b)([A-Za-z]{2,})\b', r'\1 \2', s)
    s = re.sub(r'\b202\d\s*-\s*(?=\d+)', '', s)
    
    raw_dict = {}
    
    # 第一阶段：标准地址提取引擎
    cities = "San Juan Capistrano|Twentynine Palms|Los Altos Hills|East Palo Alto|San Francisco|Redwood City|Castro Valley|Mountain View|Walnut Creek|Santa Clara|Dublin City|Buena Park|Buneva Park|San Leandro|San Lorenzo|Pleasanton|Santa Cruz|Morgan Hill|Menlo Park|Los Gatos|Palo Alto|San Ramon|Laguna Niguel|Santa Ana|El Cerrito|Los Altos|San Jose|Sunnyvale|Campbell|Cupertino|Cuppertino|Atherton|Concord|Milpitas|Fremont|Hayward|Oakland|San Mateo|Livermore|Dublin|Gilroy|Belmont|Pacifica|Pasadena|Stockton|Vallejo|West Covina|Antioch|Corona|Fresno|Loomis|North Hills|Orinda|San Jacinto|Northridge|Carmichael"
    states = "AL|AK|AZ|AR|CA|California|SCA|NCA|SoCal|NorCal|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY"
    uMarker = r"(?:\b(?:Unit|Apt|Ste|Suite|Bldg|Building|Lot|Plan|Phase)\b\.?\s*#?|#)"
    pPreUnit = r"(?:(?:\b(?:Lot|Unit|Bldg|Building|Phase)\b\.?\s*#?\s*[A-Za-z0-9-]+[\.,\s;-]*)+)?"
    pDoor = pPreUnit + r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s+"
    pStreetOpt = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s+){0,4}"
    pStreet = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s+){1,4}"
    pStreetComma = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s*[,]?\s*){0,4}"
    pSuffix = r"(?:St|Street|Ave|Av|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Cir|Circle|Pkwy|Parkway|Ter|Terrace|Hwy|Highway|Trl|Trail|Sq|Square|Walk|Acre|Acres|Arce|Expressway|Expy)\b(?:\s+(?:N|S|E|W|NE|NW|SE|SW|North|South|East|West)\b)?"
    pUnit = r"(?:[\.,\s;-]*\(?" + uMarker + r"\s*[A-Za-z0-9-]+(?:[\.,/&\s;-]+" + uMarker + r"?\s*[A-Za-z0-9-]+)*\)?(?!\s*-\s*\d{3,}\b))?"
    zipLookahead = r"(?!\s*(?:&|and|/)\s*\d+)(?!\s+(?!(?:Unit|Apt|Ste|Suite|Bldg|Building|Lot|Plan|Phase|US|USA|United|CA|California)\b)[A-Za-z])"
    pZipStrict = r"[\.,\s]*(?:\b(?:US|USA)\b[\.,\s]*)?\b\d{5}(?:-\d{4})?\b"
    pZipLoose = pZipStrict + zipLookahead
    pState = r"[\.,\s]+(?:" + states + r")\b"
    pStateZipStrict = r"(?:" + pState + pZipStrict + r"|" + pState + r"|" + pZipStrict + r")"
    pStateZipLoose = r"(?:" + pState + pZipStrict + r"|" + pState + r"|" + pZipLoose + r")"
    pCityState = r"(?:[\.,\s]+(?:(?:" + cities + r")\b(?:" + pStateZipStrict + r")?|(?:[A-Za-z]+[\.,\s]+){1,3}" + pStateZipLoose + r"|" + pStateZipLoose + r"))?"

    def extract_and_clean(pattern, text, r_dict):
        matches = list(re.finditer(pattern, text, re.I))
        for m in matches:
            val = m.group(0)
            clean = reg_space.sub(' ', val).strip()
            clean = clean.replace(' , ', ', ').replace(' ; ', ', ')
            while clean.endswith((',', '.', ';')): clean = clean[:-1].strip()
            if clean and clean not in r_dict: r_dict[clean] = 1
            text = text.replace(val, ' ')
        return text

    s = extract_and_clean(pDoor + pStreetOpt + pSuffix + pUnit + pCityState, s, raw_dict)
    
    arr1B = [
        r"\b(?:N|S|E|W|North|South|East|West)\s+" + pStreet + pSuffix + pUnit + pCityState,
        pDoor + r"(?:Westmont|N\s+Capitol|North\s+Capitol)(?:\s+Lot\s+[A-Za-z0-9-]+)?\b",
        r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s*" + pStreetComma + r"[\.,\s]*(?:" + cities + r")\b(?:" + pStateZipStrict + r")?"
    ]
    for p in arr1B: s = extract_and_clean(p, s, raw_dict)
    
    pNoSuffix = pPreUnit + r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s+(?:(?!\d{3,}\b)[A-Za-z0-9'.]+[\.,\s]+){1,3}(?:(?:" + cities + r")\b(?:" + pStateZipStrict + r")?|" + pState + pZipStrict + r")"
    s = extract_and_clean(pNoSuffix, s, raw_dict)
    
    # 第二阶段
    stopWords = "for|at|in|on|to|is|are|of|the|a|an|with|from|by|amount|total|due|balance|payment|paid|invoice|inv|fee|check|const|construction|contract|project|grading|work|days|hours|units|lots|phase|stage|bldg|building|ste|suite|apt|room|installed|labor|materials|plan|plans|adu|adus|sfh|single|family|homes|inc|llc|co|email|address|phone|number|tel|cell|fax|name|exhibit|business|online|through|percent|percentage|records|only|completed|done|socal|gas|socalgas|meter|installation|new|sf|sqft|sq|bar|drop|zone|mep|hvac|plumbing|electrical|windows|doors|insulation|roof|sub|tax|remaining|labors|innovations|j&n|first|second|third|each|out|final|bathrooms|flooring|lighting|switches|completion|reaming|towards|payments|level|drywall|finish|stake|house|phases|water|office|calculations|cutsheets|hr|fire|inspection|time|unit|lot|df|dg|chat|summary|announcement|file|docs|plex|temp|power|mail|box|keys|wk|mon|cash|gennext|electricity|service|direct|pg&e|mini|split|ac|main|office|home|stock|vendor"
    p2Word = r"(?!\d+\b)(?!(" + stopWords + r")\b)[A-Za-z0-9']+"
    p2_pattern = r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)(?:\s+" + p2Word + r"(?:\s+" + p2Word + r")?(?:\s+" + p2Word + r")?)?" + pUnit + r"(?!\w)"
    
    matches = list(re.finditer(p2_pattern, s, re.I))
    unit_reg = re.compile(pUnit + r'$', re.I)
    reg_alpha = re.compile(r'[A-Za-z]')
    for m in matches:
        val = m.group(0)
        clean = reg_space.sub(' ', val).strip()
        clean = clean.replace(' , ', ', ').replace(' ; ', ', ')
        while clean.endswith((',', '.', ';')): clean = clean[:-1].strip()
        if clean:
            clean_no_unit = unit_reg.sub('', clean).strip()
            if reg_alpha.search(clean_no_unit):
                if '/' not in clean and '-' not in clean:
                    if len(clean.split(' ')) > 1:
                        if clean not in raw_dict: raw_dict[clean] = 1
                        s = s.replace(val, ' ')
                else:
                    if clean not in raw_dict: raw_dict[clean] = 1
                    s = s.replace(val, ' ')

    # 阶段 2.5
    s = re.sub(r'(?i)\b(?:' + states + r'|' + cities + r'|US|USA)\b[\.,\s;]*\d{5}(?:-\d{4})?\b' + zipLookahead, ' ', s)
    killUnit = r"(?:\b(?:Lot|Lots|Unit|Units|Phase|Phases|Apt|Ste|Suite|Bldg|Building|Plan|Plans|Parcel|Tract)\b\.?\s*#?|#)"
    s = re.sub(r'(?i)' + killUnit + r'[\.,\s;]*\d+[A-Za-z]?(?:[\.,\s/&;-]+' + killUnit + r'?[\.,\s;]*\d+[A-Za-z]?)*', ' ', s)

    # 第三阶段
    for m in multi_num_reg.finditer(s):
        clean = m.group(0).strip()
        if clean not in raw_dict: raw_dict[clean] = 1

    # 去重
    keys = list(raw_dict.keys())
    for i in range(len(keys)):
        for j in range(len(keys)):
            if i != j:
                ki, kj = keys[i], keys[j]
                if ki.lower() in kj.lower():
                    ti, tj = ki.split(), kj.split()
                    if ti and tj and ti[0].lower() == tj[0].lower():
                        if ki in raw_dict: del raw_dict[ki]

    # 终极裂变
    final_dict = {}
    for k in raw_dict.keys():
        m = door_reg.match(k)
        if m:
            doors_str = m.group(1) or ""
            rest_str = m.group(2) or ""
            for sd in single_door_reg.finditer(doors_str):
                single_addr = f"{sd.group(0)} {rest_str}".strip()
                final_dict[single_addr] = 1
        else:
            final_dict[k] = 1

    res = " | ".join(final_dict.keys())
    return res.replace("WHITELISTSTORY", "Story")

# =========================================================================
# 核心 VBA 函数 2: GET_DOOR 完美复刻
# =========================================================================
def get_door(txt):
    if txt is None or str(txt).strip() == "":
        return ""
    
    raw_str = str(txt)
    raw_dict = {}
    
    raw_str = re.sub(r'(?i)\b979\s+Story\b', '979 WHITELISTSTORY', raw_str)
    for m in re.finditer(r'(?i)\b25(?:[Ss]\.?)?(?:\s+[Ss]\.?)?\s+23rd\s*(?:[Ss](?:t|treet)?)?\b', raw_str):
        raw_dict["25 S 23rd St"] = 1
        raw_str = raw_str.replace(m.group(0), ' ')
        
    streetSuffixNegLA = r"(?!\s+(?:St|Street|Ave|Av|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Cir|Circle|Pkwy|Parkway|Ter|Terrace|Hwy|Highway|Trl|Trail|Sq|Square|Walk|Expressway|Expy)\b)"
    raw_str = re.sub(r'(?i)\b(\d{4,})\s+(?:half|1/2)\s+(?:day|hour|hr)s?\b' + streetSuffixNegLA, r'\1', raw_str)
    raw_str = re.sub(r'\$\d+(?:,\d{3})*(?:[.,]\d+)?\|', '|', raw_str)
    raw_str = raw_str.replace('\n', ' ; ').replace('\r', ' ; ')
    
    # Phase 0: at 提取
    at_skip = re.compile(r'(?i)^(the|a|an|this|that|least|same|time|once|first|last|home|office|work|site|all|both|few|many|some|any|no|every|most|more|much|other|another|such|what|which|who|where|when|how|why|if|then|than|too|very|just|also|only|even|still|already|always|never|here|there|now|today|tomorrow|yesterday|completion|signing|submittal|permit)\b')
    for m in re.finditer(r'(?i)\bat\s+([^;|]+)', raw_str):
        at_loc = m.group(1).strip()
        at_loc = re.sub(r'(?i)\b\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|min|week|weeks|month|months)\b.*$', '', at_loc)
        at_loc = re.sub(r'\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b.*$', '', at_loc)
        at_loc = re.sub(r'(?i)\bor\b.*$', '', at_loc)
        at_loc = re.sub(r'(?i)\bfor\b.*$', '', at_loc)
        at_loc = re.sub(r'(?i)\bsince\b.*$', '', at_loc)
        at_loc = re.sub(r'(?i)\b(\d{1,5})([A-Za-z]{3,})\b', r'\1 \2', at_loc)
        at_loc = re.sub(r'\s+', ' ', at_loc).strip()
        if at_loc and not at_skip.match(at_loc):
            raw_dict[at_loc] = 1
        raw_str = raw_str.replace(m.group(0), ' ')

    # 预处理清洗
    pre_patterns = [
        r'(?i)\b(?:Invoice|Inv)\b\.?\s*(?:Amount|Number|Num|No|#)?\.?\s*:?\s*(?:\$|USD)?\s*[\w.,-]+',
        r'(?i)\bInvoice[A-Za-z0-9_-]+\b',
        r'(?i)\bPolicy\s*(?:Number|Num|No\.?|Period|Date)?\s*:?\s*[\w-]+\b',
        r'(?i)\bCWO\s*Number\s*:?\s*CWO-?\d+',
        r'(?i)\bWork\s+Order\s*(?:ID|Number)?\s*:?\s*\w+-?\d+',
        r'(?i)\bEstimate\s*Number\s*:?\s*\d+',
        r'(?i)\bSVCINV-\d+',
        r'(?i)\bNo\.?\s*:?\s*\d{5,}',
        r'(?i)\bBid\s*Number\s*:?\s*\d+',
        r'合计\s*[：:]?\s*\d+(?:\.\d+)?',
        r'(?i)\b1099\s*报税',
        r'(?i)\b1099(?:-?(?:MISC|NEC|INT|DIV|K|B|G|R|S))?\s*(?:tax|form|report|income|misc)\b',
        r'(?i)\binvestment\s+amount\s*:?\s*\d+(?:,\d{3})*(?:\.\d+)?',
        r'\$\d+(?:,\d{3})*(?:[.,]\d+)?\s*\*\s*\d+(?:\.\d+)?\s*=\s*\$?\s*\d+(?:,\d{3})*(?:[.,]\d+)?',
        r'(?i)\$\d+(?:,\d{3})*(?:[.,]\d+)?\s*x\s*\d+(?:\.\d+)?\s*days?\b',
        r'(?i)\$\d+(?:,\d{3})*(?:[.,]\d+)?\s*x\s*\d+(?:\.\d+)?\b',
        r'(?i)\b\d+(?:\.\d+)?\s*days?\s*\*\s*\d+(?:\.\d+)?\b',
        r'(?i)\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\s*x\s*[（(][^）)]*[）)]',
        r'\b\d+\.\d+\s*-\s*\d+\b',
        r'\b\d+(?:\.\d+)?%\s*=\s*\d+(?:,\d{3})*(?:[.,]\d+)?',
        r'(?i)\d+(?:\.\d+)?\s*x\s*\d+(?:,\d{3})*(?:[.,]\d+)?\s*=\s*\d+(?:,\d{3})*(?:[.,]\d+)?',
        r':\s*\d+(?:,\d{3})+(?:[.,]\d+)?',
        r'(?i)(?:=\s*)?(?:(?:\$|USD)?\s*\d+(?:,\d{3})*(?:[.,]\d+)?\s*(?:days?|day|hrs?|hours?|hour|h|天|工)?\s*[\+\*]\s*)+(?:\$|USD)?\s*\d+(?:,\d{3})*(?:[.,]\d+)?(?:\s*per\s+hour)?',
        r'\b\d{1,2}/\d{1,2}/\d{2,4}\s+(?:to|TO|through|[-–])\s+\d{1,2}/\d{1,2}/\d{2,4}\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\s*[-–]\s*\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4}\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4}(?:\s+from)?\s+\d{1,2}(?::\d{2})?\s*[-–]\s*\d{1,2}(?::\d{2})?\s*(?:AM|PM)\b',
        r'(?i)\b\d{4}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s*,?\s*\d{4}\s+(?:through|to)\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s*,?\s*\d{4}',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s+to\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s*,?\s*\d{4}',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4}\b',
        r'(?i)\b\d{1,2}\s*[-–]\s*\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\b',
        r'(?i)\b\d{1,2}\s*(?:to|-)\s*\d{1,2}\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s*\d{1,2}(?:st|nd|rd|th)?(?:\s*[-–]\s*\d{1,2})?\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?,?\s+of\s+\d{4}\b',
        r'(?i)\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\d{4}\b',
        r'(?i)\(\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s*[-–]\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\.?\s+\d{1,2}\s*,?\s*\d{4}\s*\)',
        r'\b\d{2}/\d{4}(?:\s*[&和]\s*\d{2}/\d{4})*\b',
        r'\b\d{1,2}/\d{1,2}\s*[-–]\s*\d{1,2}(?!/)\b',
        r'\b\d{1,2}/\d{1,2}(?:/\d{2,4})?(?:\s*[-–]\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?)?\b',
        r'(?i)\b\d{1,2}/\d{1,2}\s+(?:salary|payroll|period|wage|fee|included)\b',
        r'(?i)\b\d{1,2}(?:\.\d{1,2})?\s+to\s+\d{1,2}(?!\.\d)\b',
        r'(?i)\b\d+(?:,\d{3})*(?:\.\d+)?\s*/\s*(?:day|days|hr|hrs|hour|hours|week|weeks|month|months)\b',
        r'(?i)\b\d{1,2}\.\d{1,2}\s+salary\b',
        r'\b\d{1,2}/\d{1,2}/\d{2,4}\b',
        r'(?i)\b\d{1,2}\.\d{1,2}\s+to\s+\d{1,2}\.\d{1,2}\b',
        r'\b\d{1,2}/\d{1,2}\s*[-–]\s*\d{1,2}/\d{1,2}(?:\s*;\s*\d{1,2}/\d{1,2}\s*[-–]\s*\d{1,2}/\d{1,2})*\b',
        r'\b\d{1,2}/\d{1,2}\s*[-–]\s*\d{1,2}\b',
        r'(?i)\b\d+\s*\(gas\s+fee\)',
        r'\b\d+"',
        r'(?i)\b\d+x\b',
        r'(?i)\b\d+\.\s*Remove\b',
        r'(?i)\b\d+(?:\.\d+)?\s*days?\s+\d+\s*min(?:utes?)?\b',
        r'(?i)(?:\b\d+(?:\.\d+)?\s*(?:days?|day|hrs?|hours?|hour|h\b|天|个?工时|个?工天|个?工)\s*)+',
        r'(?i)\b(?:half|1/2)\s+(?:day|hour|hr)s?\b' + streetSuffixNegLA,
        r'(?i)\b\d+\s*(?:months?|mon)\b',
        r'(?i)\b\d+\s*years?\b',
        r'(?i)\b\d+\s*(?:st|nd|rd|th)\s+years?\b',
        r'(?i)\b\d+\s*min(?:utes?)?\b',
        r'(?i)\b\d+\s*work(?:ers?|sers?)\b',
        r'(?i)\b\d+\s+Site\s+Safety\s+Visits?\b',
        r'(?i)\b\d+\s+Safety\s+Admin\s+per\b',
        r'(?i)\b\d+\s*(?:st|nd|rd|th)\s+payments?\b',
        r'(?i)\breimbursement\s+\d+\b',
        r'(?:每天|每小时|合计|共计)\s*\d+(?:\.\d+)?\s*(?:天|小时|元|刀|块)?',
        r'(?i)\*\s*\d+(?:\.\d+)?\s*days?\b',
        r'\*\s*\d+\.\d+\b',
        r'\*\s*\d+\s*[\(\)]',
        r'\*\s*\d+(?:,\d{3})*(?:\.\d+)?\b',
        r'(?i)\$\d+(?:,\d{3})*(?:[.,]\d+)?\.\s*[A-Za-z]+',
        r'\$\d+(?:,\d{3})*(?:[.,]\d+)?\s*[\(\)]',
        r'\$\d+(?:,\d{3})*(?:[.,]\d+)?\s*-\s*\d+(?:[.,]\d+)?',
        r'=\s*\$\d+(?:,\d{3})*(?:[.,]\d+)?',
        r'-\s*\$\d+(?:,\d{3})*(?:[.,]\d+)?',
        r'(?i)(?:\$|USD|￥)\s*\d+(?:,\d{3})*(?:[.,]\d{2})?(?!\d)',
        r'\b\d+(?:\.\d+)?%',
        r'(?:\b|\s)\d+\.\d+',
        r'(?i)\b\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*[-–]\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)\b',
        r'(?i)\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b',
        r'\b\d{1,3}(?:,\d{3})+(?:\.\d+)?',
        r'(?i)\b202\d\s+(?:MERCEDES|TOYOTA|RAM|IPRHR|TRAILERS|FORD|HONDA|CHEVY|BMW|LEXUS|PJ|PROMASTER|TUNDRA|CLASS|Hall|Income|tax|Event|year|年会)\b',
        r'(?i)\b(?:period|year|January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*[,]?\s*(20\d{2})\b',
        r'(?i)\b\d{3,4}\s+(?:STANDARD|PROMASTER|TUNDRA|CLASS)\b',
        r'(?i)\b\d{4}\s+design\s+fee\b',
        r'(?i)\b\d{4}\s+(?:old\s+)?facility\b',
        r'(?i)\b\d{4}\s+facility\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-zA-Z]*\s+payment',
        r'\b\(\d{3}\)\s*\d{3}[-.\s]\d{4}\b',
        r'\b\d{3}[-.]\d{3}[-.]\d{4}\b',
        r'\b\d{3}\s+\d{3}\s+\d{4}\b',
        r'(?i)\b\d+\s+\d+\s*amp\s+Air\s+Compressor\b',
        r'(?i)\b\d+\s*(?:amp|v|watts|Air Compressor|Generator)\b',
        r'(?i)\b(?:Plan|Project\s+Plan|Phase)\s*\d+\b',
        r'(?i)\bTask\s+\d+\b',
        r'(?i)\b\d+\s*x\s*\d+(?:\s*\(\d+\s*pcs?\))?\b',
        r'(?i)\b\d+\s*(?:pc|pcs|foamboards?|panels?|station|of|windows|doors|sqft|locks?|exterior|existing|qty|copies|pager|TV|Stand|Inch)\b',
        r'(?i)\b(?:ending in|ending|ends in|account|routing)\s+\d+\b',
        r'(?i)\bcard\s+\d+\b',
        r'(?i)#\d+\s+Lumber\b',
        r'(?i)\bLumber\s+\d+\b',
        r'(?i)\bfor\s+record\s+only\b',
        r'(?i)\bMatterport\s+Pro\s*\d+\b',
        r'(?i)\bsub\s*total\s+\d+\b',
        r'(?i)\b\d+\.\s+(?:Removal|Connection|Installation|Repair|Replacement|Inspection|Cleaning|Painting|Demolition|Preparation|Primer|Texture|Finish|January|February|March|April|May|June|July|August|September|October|November|December)\b',
        r'(?i)\bFloor\s+\d+\b',
        r'(?i)\b\d+\s*yard\b',
        r'(?i)\b\d+\s*feet\b',
        r'(?i)\b\d+(?:st|nd|rd|th)\s+part\b',
        r'\b\d+(?:\.\d+)?"\b',
        r'(?i)\bCompaction\s+curve\s+\d+\b',
        r'(?i)\bFestival\s+\d+\b',
        r'(?i)\balignment\b',
        r'\b\d+\*+',
        r'(?i)\b\d+_[A-Za-z]+',
        r'(?i)\b[A-Z]\d+-\d+_[A-Za-z]+',
        r'(?i)\b\d+-\d+-\d+:[A-Za-z]+',
        r'(?i)\bTriangle-\d+-Unit\b',
        r'(?i)\b\d+-\d+\s+Expense\b',
        r'(?i)\bMcClellan\s+Association\b',
        r'\d+-\d+月份?工费',
        r'\d+-\d+月',
        r'一共\s*\d+(?:\.\d+)?',
        r'\d+\s*(?:个)?(?:工|工天|工时|工费)',
        r'\d+(?:\.\d+)?\s*(?:定金|尾款|首付|美金|刀|元|块|万|千|百)',
        r'\d+月\d+日',
        r'\d+月(?:份)?',
        r'[\u4e00-\u9fa5]+'
    ]
    for p in pre_patterns:
        raw_str = re.sub(p, ' ', raw_str)
        
    # 段提取
    segSkipWords = "for|in|on|to|is|are|of|the|a|an|with|from|by|at|and|or|but|not|no|so|if|as|up|amount|total|due|balance|payment|paid|invoice|inv|fee|check|per|const|construction|contract|project|grading|work|days|hours|units|lots|phase|stage|bldg|building|ste|suite|apt|room|installed|labor|materials|plan|plans|adu|adus|sfh|single|family|homes|inc|llc|co|email|address|phone|number|tel|cell|fax|name|exhibit|business|online|through|percent|percentage|records|only|completed|done|socal|gas|socalgas|meter|installation|new|sf|sqft|sq|bar|drop|zone|mep|hvac|plumbing|electrical|windows|doors|insulation|roof|sub|tax|remaining|labors|innovations|first|second|third|each|out|final|bathrooms|flooring|lighting|switches|completion|reaming|towards|payments|level|drywall|finish|stake|house|phases|water|office|calculations|cutsheets|hr|fire|hall|event|inspection|time|unit|lot|df|dg|chat|summary|announcement|standard|file|docs|plex|temp|power|mail|box|keys|wk|mon|cash|income|gennext|electricity|service|direct|pg&e|mini|split|ac|period|main|home|stock|salary|dumpster|reimbursement|zelle|rate|raised|since|record|bid|lumber|card|matterport|subtotal|removal|connection|floor|yard|feet|part|jobsite|alignment|festival|compaction|curve|exterior|existing|locks|tracks|rattle|storage|shelves|renewal|license|speedcon|tools|triangle|task|policy|estimate|cwo|svcinv|retainer|excess|airfare|hotel|parking|investment|facility|expense|constant|design|workers|safety|admin|per|site|visits|association|mcclellan|pro|standard|promaster|reimbursement|renewal|business|lunch|weijie|zhong|xianting|qu|ew|retainer|excess|hours|january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec|h|min|am|pm|remove|mileage|receipts|hoa|dues|tv|stand|inch|buy|qty|copies|pager|effective|foamboards|pc|pcs"
    seg_pattern = r"(?i)\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s+((?!(?:" + segSkipWords + r")\b)(?:[A-Za-z]|\d{1,2}(?:st|nd|rd|th)?)[A-Za-z0-9'.]*(?:\s+(?!(?:" + segSkipWords + r")\b)[A-Za-z0-9'.]+){0,5})"
    
    for seg in raw_str.split('|'):
        seg = re.sub(r'\s+', ' ', seg).strip()
        if not seg: continue
        m = re.search(seg_pattern, seg)
        if m:
            segAddr = m.group(0).strip()
            while segAddr.endswith((',', '.', ';', ':')): segAddr = segAddr[:-1].strip()
            if segAddr: raw_dict[segAddr] = 1

    s = raw_str.replace('（', ' , ').replace('）', ' , ').replace('(', ' , ').replace(')', ' , ')
    s = s.replace('，', ' , ').replace(',', ' , ').replace('、', ' , ').replace('&', ' & ')
    s = re.sub(r'(?i)\band\b', ' , ', s)
    s = " " + s.replace('_', ' ') + " "
    s = re.sub(r'(?i)\b(?:SFR|SFH|ADU)\b', ' ', s)
    s = re.sub(r'(?i)\bModel\b\s*\d+\b', ' ', s)
    s = re.sub(r'(?i)\bjobsite\b', ' ', s)

    # Phase 1
    cities = "San Juan Capistrano|Twentynine Palms|Los Altos Hills|East Palo Alto|San Francisco|Redwood City|Castro Valley|Mountain View|Walnut Creek|Santa Clara|Dublin City|Buena Park|Buneva Park|San Leandro|San Lorenzo|Pleasanton|Santa Cruz|Morgan Hill|Menlo Park|Los Gatos|Palo Alto|San Ramon|Laguna Niguel|Santa Ana|El Cerrito|Los Altos|San Jose|Sunnyvale|Campbell|Cupertino|Cuppertino|Atherton|Concord|Milpitas|Fremont|Hayward|Oakland|San Mateo|Livermore|Dublin|Gilroy|Belmont|Pacifica|Pasadena|Stockton|Vallejo|West Covina|Antioch|Corona|Fresno|Loomis|North Hills|Orinda|San Jacinto|Northridge|Carmichael"
    states = "AL|AK|AZ|AR|CA|California|SCA|NCA|SoCal|NorCal|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY"
    uMarker = r"(?:\b(?:Unit|Apt|Ste|Suite|Bldg|Building|Lot|Plan|Phase)\b\.?\s*#?|#)"
    pPreUnit = r"(?:(?:\b(?:Lot|Unit|Bldg|Building|Phase)\b\.?\s*#?\s*[A-Za-z0-9-]+[.,\s;-]*)+)?"
    pDoor = pPreUnit + r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s+"
    pStreetOpt = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s+){0,4}"
    pStreet = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s+){1,4}"
    pStreetComma = r"(?:(?!\d{3,}\b)[A-Za-z0-9'.]+\s*[,]?\s*){0,4}"
    pSuffix = r"(?:St|Street|Ave|Av|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Ct|Court|Way|Pl|Place|Cir|Circle|Pkwy|Parkway|Ter|Terrace|Hwy|Highway|Trl|Trail|Sq|Square|Walk|Expressway|Expy)\b(?:\s+(?:N|S|E|W|NE|NW|SE|SW|North|South|East|West)\b)?"
    pUnit = r"(?:[.,\s;-]*\(?" + uMarker + r"\s*[A-Za-z0-9-]+(?:[.,/&\s;-]+" + uMarker + r"?\s*[A-Za-z0-9-]+)*\)?(?!\s*-\s*\d{3,}\b))?"
    zipLookahead = r"(?!\s*(?:&|and|/)\s*\d+)(?!\s+(?!(?:Unit|Apt|Ste|Suite|Bldg|Building|Lot|Plan|Phase|US|USA|United|CA|California)\b)[A-Za-z])"
    pZipStrict = r"[.,\s]*(?:\b(?:US|USA)\b[.,\s]*)?\b\d{5}(?:-\d{4})?\b"
    pZipLoose = pZipStrict + zipLookahead
    pState = r"[.,\s]+(?:" + states + r")\b"
    pStateZipStrict = r"(?:" + pState + pZipStrict + r"|" + pState + r"|" + pZipStrict + r")"
    pStateZipLoose = r"(?:" + pState + pZipStrict + r"|" + pState + r"|" + pZipLoose + r")"
    pCityState = r"(?:[.,\s]+(?:(?:" + cities + r")\b(?:" + pStateZipStrict + r")?|(?:[A-Za-z]+[.,\s]+){1,3}" + pStateZipLoose + r"|" + pStateZipLoose + r"))?"

    def extract_and_clean_2(pattern, text, r_dict):
        for m in re.finditer(pattern, text, re.I):
            val = m.group(0)
            clean = re.sub(r'\s+', ' ', val).strip()
            clean = clean.replace(' , ', ', ').replace(' ; ', ', ')
            while clean.endswith((',', '.', ';')): clean = clean[:-1].strip()
            if clean and clean not in r_dict: r_dict[clean] = 1
            text = text.replace(val, ' ')
        return text

    s = extract_and_clean_2(pDoor + pStreetOpt + pSuffix + pUnit + pCityState, s, raw_dict)
    arr1B = [
        r"\b(?:N|S|E|W|North|South|East|West)\s+" + pStreet + pSuffix + pUnit + pCityState,
        pDoor + r"(?:Westmont|N\s+Capitol|North\s+Capitol)(?:\s+Lot\s+[A-Za-z0-9-]+)?\b",
        r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s*" + pStreetComma + r"[.,\s]*(?:" + cities + r")\b(?:" + pStateZipStrict + r")?"
    ]
    for p in arr1B: s = extract_and_clean_2(p, s, raw_dict)
    pNoSuffix = pPreUnit + r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)\s+(?:(?!\d{3,}\b)[A-Za-z0-9'.]+[.,\s]+){1,3}(?:(?:" + cities + r")\b(?:" + pStateZipStrict + r")?|" + pState + pZipStrict + r")"
    s = extract_and_clean_2(pNoSuffix, s, raw_dict)

    # Phase 2
    stopWords2 = "for|in|on|to|is|are|of|the|a|an|with|from|by|at|amount|total|due|balance|payment|paid|invoice|inv|fee|check|const|construction|contract|project|grading|work|days|hours|units|lots|phase|stage|bldg|building|ste|suite|apt|room|installed|labor|materials|plan|plans|adu|adus|sfh|single|family|homes|inc|llc|co|email|address|phone|number|tel|cell|fax|name|exhibit|business|online|through|percent|percentage|records|only|completed|done|socal|gas|socalgas|meter|installation|new|sf|sqft|sq|bar|drop|zone|mep|hvac|plumbing|electrical|windows|doors|insulation|roof|sub|tax|remaining|labors|innovations|j&n|first|second|third|each|out|final|bathrooms|flooring|lighting|switches|completion|reaming|towards|payments|level|drywall|finish|stake|house|phases|water|office|calculations|cutsheets|hr|fire|hall|event|inspection|time|unit|lot|df|dg|chat|summary|announcement|standard|file|docs|plex|temp|power|mail|box|keys|wk|mon|cash|income|gennext|electricity|service|direct|pg&e|mini|split|ac|period|main|home|stock|salary|dumpster|reimbursement|报税|zelle|师傅|工费|工资|补贴|rate|raised|since|june|jul|record|bid|lumber|card|matterport|subtotal|removal|connection|floor|yard|feet|part|jobsite|alignment|festival|compaction|curve|exterior|existing|locks|tracks|rattle|storage|shelves|renewal|license|speedcon|tools|triangle|task|policy|estimate|cwo|svcinv|retainer|excess|airfare|hotel|parking|investment|facility|expense|constant|design|workers|safety|admin|per|site|visits|association|mcclellan|pro|standard|promaster|reimbursement|h|min|am|pm|remove|mileage|receipts|hoa|dues|tv|stand|inch|buy|qty|copies|pager|effective|foamboards|pc|pcs"
    p2Word = r"(?!\d+\b)(?!(" + stopWords2 + r")\b)[A-Za-z0-9']+"
    p2_pattern = r"\b(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})*)(?:\s+" + p2Word + r"(?:\s+" + p2Word + r")?(?:\s+" + p2Word + r")?)?" + pUnit + r"(?!\w)"
    
    unit_reg = re.compile(pUnit + r'$', re.I)
    reg_alpha = re.compile(r'[A-Za-z]')
    for m in re.finditer(p2_pattern, s, re.I):
        val = m.group(0)
        clean = re.sub(r'\s+', ' ', val).strip()
        clean = clean.replace(' , ', ', ').replace(' ; ', ', ')
        while clean.endswith((',', '.', ';')): clean = clean[:-1].strip()
        if clean:
            clean_no_unit = unit_reg.sub('', clean).strip()
            if reg_alpha.search(clean_no_unit):
                if '/' not in clean and '-' not in clean:
                    if len(clean.split(' ')) > 1:
                        if clean not in raw_dict: raw_dict[clean] = 1
                        s = s.replace(val, ' ')
                else:
                    if clean not in raw_dict: raw_dict[clean] = 1
                    s = s.replace(val, ' ')

    s = re.sub(r'(?i)\bCA\s+\d{5}(?:-\d{4})?\b', ' ', s)

    # Phase 3
    for m in re.finditer(r'\b\d{1,5}(?:st|nd|rd|th|[A-Za-z]{1,2}|\s+sf)?\b', s, re.I):
        clean = m.group(0).strip()
        if clean.isdigit():
            if int(clean) >= 10:
                if clean not in raw_dict: raw_dict[clean] = 1
        else:
            if clean not in raw_dict: raw_dict[clean] = 1

    # 后处理
    noNumWhitelist = re.compile(r"(?i)^westmont$|^kassa$|^lisa'?s?\s*house$|^ncc$|^南加$|^n\s+capitol$|^north\s+capitol$")
    keys_to_remove = []
    for k in raw_dict.keys():
        if not re.search(r'\d', k) and not noNumWhitelist.match(k):
            keys_to_remove.append(k)
    for k in keys_to_remove: del raw_dict[k]

    keys = list(raw_dict.keys())
    for i in range(len(keys)):
        for j in range(len(keys)):
            if i != j:
                ki, kj = keys[i], keys[j]
                if f" {ki.lower()} " in f" {kj.lower()} ":
                    if ki in raw_dict: del raw_dict[ki]

    final_dict = {}
    noSplitReg = re.compile(r"^\d{5,}[A-Za-z]{0,2}\s*-\s*\d{1,4}[A-Za-z]{0,2}$")
    wlProtectReg = re.compile(r"(?i)^\d+\s+[NSEW]\.?\s+\d+(?:st|nd|rd|th)")
    door_reg = re.compile(r'^(\d+[A-Za-z]{0,2}(?:\s*[/&-]\s*\d+[A-Za-z]{0,2})+)(?:\s+(.+))?$')
    single_door_reg = re.compile(r'\b\d+[A-Za-z]{0,2}\b')

    for k in raw_dict.keys():
        if wlProtectReg.match(k):
            final_dict[k] = 1
        else:
            m = door_reg.match(k)
            if m:
                doors_str = m.group(1) or ""
                rest_str = m.group(2) or ""
                if noSplitReg.match(doors_str):
                    final_dict[k] = 1
                else:
                    for sd in single_door_reg.finditer(doors_str):
                        single_addr = f"{sd.group(0)} {rest_str}".strip()
                        final_dict[single_addr] = 1
            else:
                final_dict[k] = 1

    res = " | ".join(final_dict.keys())
    return res.replace("WHITELISTSTORY", "Story")

# =========================================================================
# 辅助函数
# =========================================================================
def get_url(cell_data, cell_form):
    """提取超链接，支持真实链接和 FORMULATEXT 提取"""
    if cell_form and cell_form.hyperlink:
        return cell_form.hyperlink.target
    if cell_form and cell_form.value and isinstance(cell_form.value, str):
        if cell_form.value.upper().startswith('=HYPERLINK('):
            m = re.search(r'=HYPERLINK\("([^"]+)"', cell_form.value, re.I)
            if m: return m.group(1)
    return ""

def get_val(ws_data, row, col_idx):
    if col_idx is None: return ""
    v = ws_data.cell(row=row, column=col_idx).value
    return "" if v is None else v

def get_col_idx(ws, header_name, exact=True):
    for cell in ws[1]:
        if cell.value:
            if exact and str(cell.value).strip() == header_name:
                return cell.column
            elif not exact and header_name.lower() in str(cell.value).lower():
                return cell.column
    return None

def get_cols_by_search(ws, search_str):
    cols = []
    for cell in ws[1]:
        if cell.value and search_str.lower() in str(cell.value).lower():
            cols.append(cell.column)
    return cols

def col_letter_to_idx(letter):
    return openpyxl.utils.column_index_from_string(letter)

LEGACY_TOTAL_HEADERS = ["流程编号/时间", "流程状态", "流程描述PROJECT", "流程是否有附件", "流程附件URL", 
                        "流程附件数量", "流程描述Reason for payment", "流程描述Details", "流程描述COST CODE", 
                        "流程付款人", "流程收款人", "流程金额", "流程拆分金额", "VBA代码识别D门牌号", 
                        "VBA代码识别FG门牌号", "流程VBA分析项目地址"]

# =========================================================================
# 主处理逻辑
# =========================================================================
def analyze_workbook(input_file):
    print("正在加载工作簿 (这可能需要一些时间)...")
    wb_data = openpyxl.load_workbook(input_file, data_only=True)
    wb_form = openpyxl.load_workbook(input_file, data_only=False)
    analysis_rows = []

    def append_row(row_data):
        analysis_rows.append(dict(zip(LEGACY_TOTAL_HEADERS, row_data)))

    # ---------------------------------------------------------
    # 1. Construction Cost Request
    # ---------------------------------------------------------
    sheet_name = 'Construction Cost Request'
    if sheet_name in wb_data.sheetnames:
        print(f"处理 {sheet_name}...")
        ws_d = wb_data[sheet_name]
        ws_f = wb_form[sheet_name]
        col_pay_comp = get_col_idx(ws_d, "Payment Company")
        
        for r in range(2, ws_d.max_row + 1):
            if get_val(ws_d, r, 1) == "": continue
            
            b = get_val(ws_d, r, col_letter_to_idx('A'))
            c = get_val(ws_d, r, col_letter_to_idx('B'))
            
            l_val = get_val(ws_d, r, col_letter_to_idx('L'))
            az_val = get_val(ws_d, r, col_letter_to_idx('AZ'))
            d = l_val if l_val not in ("", 0) else (az_val if az_val not in ("", 0) else "")
            
            url_aa = get_url(ws_d.cell(r, col_letter_to_idx('AA')), ws_f.cell(r, col_letter_to_idx('AA')))
            url_z = get_url(ws_d.cell(r, col_letter_to_idx('Z')), ws_f.cell(r, col_letter_to_idx('Z')))
            e = "有" if url_aa else ("有" if url_z else "无")
            f = url_aa if url_aa else (url_z if url_z else "")
            g = get_val(ws_d, r, col_letter_to_idx('AA')) if url_aa else (get_val(ws_d, r, col_letter_to_idx('Z')) if url_z else get_val(ws_d, r, col_letter_to_idx('AA')))
            
            h = get_val(ws_d, r, col_letter_to_idx('K'))
            
            w_val = str(get_val(ws_d, r, col_letter_to_idx('W'))).strip()
            aw_val = get_val(ws_d, r, col_letter_to_idx('AW'))
            i_val = aw_val if w_val in ("", "N/A", "NA") else w_val
            i_val = "" if i_val == 0 else i_val
            
            j = ""
            k = get_val(ws_d, r, col_pay_comp)
            
            ax_val = get_val(ws_d, r, col_letter_to_idx('AX'))
            t_val = get_val(ws_d, r, col_letter_to_idx('T'))
            l = ax_val if ax_val not in ("", 0) else (t_val if t_val not in ("", 0) else "")
            
            n_val = get_val(ws_d, r, col_letter_to_idx('N'))
            ay_val = get_val(ws_d, r, col_letter_to_idx('AY'))
            m = n_val if n_val not in ("", 0) else (ay_val if ay_val not in ("", 0) else "")
            
            n = ""
            o = get_door_address(d)
            p = get_door(f"{h} | {i_val}") if o == "" else ""
            q = "" if o == "" and p == "" else (p if o == "" else (o if p == "" else f"{o} | {p}"))
            
            row_data = [b, c, d, e, f, g, h, i_val, j, k, l, m, n, o, p, q]
            append_row(row_data)

    # ---------------------------------------------------------
    # 2. Construction Cost Request（1）
    # ---------------------------------------------------------
    sheet_name = 'Construction Cost Request（1）'
    if sheet_name in wb_data.sheetnames:
        print(f"处理 {sheet_name}...")
        ws_d = wb_data[sheet_name]
        ws_f = wb_form[sheet_name]
        col_pay_comp = get_col_idx(ws_d, "Payment Company")
        col_cd = get_col_idx(ws_d, "Cost Code Detail")
        col_l3 = get_col_idx(ws_d, "Cost Code Level 3")
        col_l2 = get_col_idx(ws_d, "Cost Code Level 2")
        col_l1 = get_col_idx(ws_d, "Cost Code Level 1")
        
        for r in range(2, ws_d.max_row + 1):
            if get_val(ws_d, r, 1) == "": continue
            
            b = get_val(ws_d, r, col_letter_to_idx('A'))
            c = get_val(ws_d, r, col_letter_to_idx('B'))
            
            l_val = get_val(ws_d, r, col_letter_to_idx('L'))
            am_val = get_val(ws_d, r, col_letter_to_idx('AM'))
            d = l_val if l_val not in ("", 0) else (am_val if am_val not in ("", 0) else "")
            
            url_al = get_url(ws_d.cell(r, col_letter_to_idx('AL')), ws_f.cell(r, col_letter_to_idx('AL')))
            url_ak = get_url(ws_d.cell(r, col_letter_to_idx('AK')), ws_f.cell(r, col_letter_to_idx('AK')))
            e = "有" if url_al else ("有" if url_ak else "无")
            f = url_al if url_al else (url_ak if url_ak else "")
            g = get_val(ws_d, r, col_letter_to_idx('AL')) if url_al else (get_val(ws_d, r, col_letter_to_idx('AK')) if url_ak else get_val(ws_d, r, col_letter_to_idx('AL')))
            
            h = get_val(ws_d, r, col_letter_to_idx('K'))
            
            ah_val = str(get_val(ws_d, r, col_letter_to_idx('AH'))).strip()
            av_val = get_val(ws_d, r, col_letter_to_idx('AV'))
            i_val = av_val if ah_val in ("", "N/A", "NA") else ah_val
            i_val = "" if i_val == 0 else i_val
            
            def is_inv(v): return str(v).strip().upper() in ("", "N/A", "NA")
            v_cd = get_val(ws_d, r, col_cd)
            v_l3 = get_val(ws_d, r, col_l3)
            v_l2 = get_val(ws_d, r, col_l2)
            v_l1 = get_val(ws_d, r, col_l1)
            j = v_cd if not is_inv(v_cd) else (v_l3 if not is_inv(v_l3) else (v_l2 if not is_inv(v_l2) else (v_l1 if not is_inv(v_l1) else "")))
            
            k = get_val(ws_d, r, col_pay_comp)
            
            w_val = get_val(ws_d, r, col_letter_to_idx('W'))
            dp_val = get_val(ws_d, r, col_letter_to_idx('DP'))
            l = w_val if w_val not in ("", 0) else (dp_val if dp_val not in ("", 0) else "")
            
            p_val = get_val(ws_d, r, col_letter_to_idx('P'))
            an_val = get_val(ws_d, r, col_letter_to_idx('AN'))
            m = p_val if p_val not in ("", 0) else (an_val if an_val not in ("", 0) else "")
            
            n = ""
            o = get_door_address(d)
            p = get_door(f"{h} | {i_val}") if o == "" else ""
            q = "" if o == "" and p == "" else (p if o == "" else (o if p == "" else f"{o} | {p}"))
            
            row_data = [b, c, d, e, f, g, h, i_val, j, k, l, m, n, o, p, q]
            append_row(row_data)

    # ---------------------------------------------------------
    # 3. Construction Cost Request（1）（2）
    # ---------------------------------------------------------
    sheet_name = 'Construction Cost Request（1）（2）'
    if sheet_name in wb_data.sheetnames:
        print(f"处理 {sheet_name}...")
        ws_d = wb_data[sheet_name]
        ws_f = wb_form[sheet_name]
        col_pay_comp = get_col_idx(ws_d, "Payment Company")
        col_hc = get_col_idx(ws_d, "Payment Details-Hard Cost Cost Code")
        col_l3 = get_col_idx(ws_d, "Cost Code Level 3")
        col_l2 = get_col_idx(ws_d, "Cost Code Level 2")
        col_l1 = get_col_idx(ws_d, "Cost Code Level 1")
        col_pl3 = get_col_idx(ws_d, "Payment Details-Cost Code Level 3")
        col_pl2 = get_col_idx(ws_d, "Payment Details-Cost Code Level 2")
        col_pl1 = get_col_idx(ws_d, "Payment Details-Cost Code Level 1")
        col_amt = get_col_idx(ws_d, "Payment Details-Amount")
        
        for r in range(2, ws_d.max_row + 1):
            if get_val(ws_d, r, 1) == "": continue
            
            b = get_val(ws_d, r, col_letter_to_idx('A'))
            c = get_val(ws_d, r, col_letter_to_idx('B'))
            
            bh = get_val(ws_d, r, col_letter_to_idx('BH'))
            bk = get_val(ws_d, r, col_letter_to_idx('BK'))
            l_val = get_val(ws_d, r, col_letter_to_idx('L'))
            av = get_val(ws_d, r, col_letter_to_idx('AV'))
            d = bh if bh not in ("", 0) else (bk if bk not in ("", 0) else (l_val if l_val not in ("", 0) else (av if av not in ("", 0) else "")))
            
            url_ap = get_url(ws_d.cell(r, col_letter_to_idx('AP')), ws_f.cell(r, col_letter_to_idx('AP')))
            url_ao = get_url(ws_d.cell(r, col_letter_to_idx('AO')), ws_f.cell(r, col_letter_to_idx('AO')))
            e = "有" if url_ap else ("有" if url_ao else "无")
            f = url_ap if url_ap else (url_ao if url_ao else "")
            g = get_val(ws_d, r, col_letter_to_idx('AP')) if url_ap else (get_val(ws_d, r, col_letter_to_idx('AO')) if url_ao else get_val(ws_d, r, col_letter_to_idx('AP')))
            
            k_val = get_val(ws_d, r, col_letter_to_idx('K'))
            bm_val = get_val(ws_d, r, col_letter_to_idx('BM'))
            h = k_val if k_val not in ("", 0) else (bm_val if bm_val not in ("", 0) else "")
            
            ak_val = get_val(ws_d, r, col_letter_to_idx('AK'))
            i_val = "" if ak_val == 0 else ak_val
            
            def is_inv(v): return str(v).strip().upper() in ("", "N/A", "NA")
            v_hc = get_val(ws_d, r, col_hc)
            v_l3 = get_val(ws_d, r, col_l3)
            v_l2 = get_val(ws_d, r, col_l2)
            v_l1 = get_val(ws_d, r, col_l1)
            v_pl3 = get_val(ws_d, r, col_pl3)
            v_pl2 = get_val(ws_d, r, col_pl2)
            v_pl1 = get_val(ws_d, r, col_pl1)
            j = v_hc if not is_inv(v_hc) else (v_l3 if not is_inv(v_l3) else (v_l2 if not is_inv(v_l2) else (v_l1 if not is_inv(v_l1) else (v_pl3 if not is_inv(v_pl3) else (v_pl2 if not is_inv(v_pl2) else (v_pl1 if not is_inv(v_pl1) else ""))))))
            
            k = get_val(ws_d, r, col_pay_comp)
            
            z_val = get_val(ws_d, r, col_letter_to_idx('Z'))
            cp_val = get_val(ws_d, r, col_letter_to_idx('CP'))
            bz_val = get_val(ws_d, r, col_letter_to_idx('BZ'))
            l = z_val if z_val not in ("", 0) else (cp_val if cp_val not in ("", 0) else (bz_val if bz_val not in ("", 0) else ""))
            
            s_val = get_val(ws_d, r, col_letter_to_idx('S'))
            aw_val = get_val(ws_d, r, col_letter_to_idx('AW'))
            bs_val = get_val(ws_d, r, col_letter_to_idx('BS'))
            m = s_val if s_val not in ("", 0) else (aw_val if aw_val not in ("", 0) else (bs_val if bs_val not in ("", 0) else ""))
            
            n = get_val(ws_d, r, col_amt)
            o = get_door_address(d)
            p = get_door(f"{h} | {i_val}") if o == "" else ""
            q = "" if o == "" and p == "" else (p if o == "" else (o if p == "" else f"{o} | {p}"))
            
            row_data = [b, c, d, e, f, g, h, i_val, j, k, l, m, n, o, p, q]
            append_row(row_data)

    # ---------------------------------------------------------
    # 4. Payment Request 2026
    # ---------------------------------------------------------
    sheet_name = 'Payment Request 2026'
    if sheet_name in wb_data.sheetnames:
        print(f"处理 {sheet_name}...")
        ws_d = wb_data[sheet_name]
        ws_f = wb_form[sheet_name]
        
        cols_proj = get_cols_by_search(ws_d, "-project")
        col_attach = get_col_idx(ws_d, "Invoice/Receipt Attachments")
        cols_reason = get_cols_by_search(ws_d, "-Reason for payment")
        cols_cost = get_cols_by_search(ws_d, "Cost Code")
        cols_comp = get_cols_by_search(ws_d, "Payment Company")
        cols_total = get_cols_by_search(ws_d, "Confirm Total Amount")
        
        # 查找同时包含 Payment Details 和 -Amount 的列
        cols_amt = []
        for cell in ws_d[1]:
            if cell.value and "Payment Details" in str(cell.value) and "-Amount" in str(cell.value):
                cols_amt.append(cell.column)
                
        for r in range(2, ws_d.max_row + 1):
            if get_val(ws_d, r, 1) == "": continue
            
            b = get_val(ws_d, r, col_letter_to_idx('A'))
            c = get_val(ws_d, r, col_letter_to_idx('B'))
            
            d = ""
            for c_idx in cols_proj:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "": d = v; break
                
            url_f = get_url(ws_d.cell(r, col_attach), ws_f.cell(r, col_attach)) if col_attach else ""
            e = "有" if url_f else "无"
            f = url_f
            g = get_val(ws_d, r, col_attach)
            
            h = ""
            for c_idx in cols_reason:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "": h = v; break
                
            i_val = ""
            
            j = ""
            for c_idx in cols_cost:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "" and re.search(r'\d', str(v)): j = v; break
                
            k = ""
            for c_idx in cols_comp:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "": k = v; break
                
            l_val = ""

            m = ""
            for c_idx in cols_total:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "": m = v; break
                
            n = ""
            for c_idx in cols_amt:
                v = get_val(ws_d, r, c_idx)
                if str(v).strip() != "": n = v; break
                
            o = get_door_address(d)
            p = get_door(f"{h} | {i_val}") if o == "" else ""
            q = "" if o == "" and p == "" else (p if o == "" else (o if p == "" else f"{o} | {p}"))
            
            row_data = [b, c, d, e, f, g, h, i_val, j, k, l_val, m, n, o, p, q]
            append_row(row_data)

    # ---------------------------------------------------------
    # 5. Ramp
    # ---------------------------------------------------------
    sheet_name = 'Ramp'
    if sheet_name in wb_data.sheetnames:
        print(f"处理 {sheet_name}...")
        ws_d = wb_data[sheet_name]
        ws_f = wb_form[sheet_name]
        
        col_date = get_col_idx(ws_d, "Transaction Date")
        col_proj = get_col_idx(ws_d, "Intacct Project")
        col_receipt = get_col_idx(ws_d, "Has Receipt")
        col_link = get_col_idx(ws_d, "Receipts Link")
        col_memo = get_col_idx(ws_d, "Memo")
        col_cat = get_col_idx(ws_d, "Intacct Category")
        col_cid = get_col_idx(ws_d, "Cost Code ID")
        col_ccode = get_col_idx(ws_d, "Cost Code")
        col_user = get_col_idx(ws_d, "User")
        col_card = get_col_idx(ws_d, "Card Last 4")
        col_merch = get_col_idx(ws_d, "Merchant Name")
        col_amt = get_col_idx(ws_d, "Amount")
        
        for r in range(2, ws_d.max_row + 1):
            if get_val(ws_d, r, col_date) == "": continue
            
            # 日期解析逻辑
            raw_date = str(get_val(ws_d, r, col_date)).replace('\xa0', ' ').strip()
            v_date = raw_date.split(' ')[0] if raw_date else ""
            b = ""
            if v_date:
                if v_date.replace('.', '', 1).isdigit():
                    try:
                        # Excel 序列号转日期
                        dt = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=float(v_date))
                        b = dt.strftime("%Y%m%d")
                    except: pass
                else:
                    t = v_date.replace('-', '/').replace('\\', '/')
                    parts = t.split('/')
                    if len(parts) == 3:
                        try:
                            p1, p2, p3 = int(parts[0]), int(parts[1]), int(parts[2])
                            if p1 > 1000: b = f"{p1}{p2:02d}{p3:02d}"
                            elif p3 < 100: b = f"20{p3:02d}{p1:02d}{p2:02d}"
                            else: b = f"{p3}{p1:02d}{p2:02d}"
                        except: pass
            
            c = "Ramp"
            d = get_val(ws_d, r, col_proj)
            e = get_val(ws_d, r, col_receipt)
            
            url_f = get_url(ws_d.cell(r, col_link), ws_f.cell(r, col_link)) if col_link else ""
            f = url_f if url_f else get_val(ws_d, r, col_link)
            g = ""
            
            h = get_val(ws_d, r, col_memo)
            i_val = f"{get_val(ws_d, r, col_cat)} {h}".strip()
            
            v_cid = get_val(ws_d, r, col_cid)
            v_ccode = get_val(ws_d, r, col_ccode)
            t_cid = v_cid if v_cid not in ("", 0) else ""
            t_ccode = v_ccode if v_ccode not in ("", 0) else ""
            j = f"{t_cid} {t_ccode}".strip()
            
            k = f"{get_val(ws_d, r, col_user)} - {get_val(ws_d, r, col_card)}"
            l = get_val(ws_d, r, col_merch)
            m = get_val(ws_d, r, col_amt)
            n = ""
            
            o = get_door_address(d)
            p = get_door(f"{h} | {i_val}") if o == "" else ""
            q = "" if o == "" and p == "" else (p if o == "" else (o if p == "" else f"{o} | {p}"))
            
            row_data = [b, c, d, e, f, g, h, i_val, j, k, l, m, n, o, p, q]
            append_row(row_data)

    print(f"处理完成！共分析 {len(analysis_rows)} 行。")
    wb_data.close()
    wb_form.close()
    return analysis_rows

def process_workbook(input_file, output_file=None):
    rows = analyze_workbook(input_file)
    if output_file is None:
        return rows

    wb_out = openpyxl.Workbook()
    ws_out = wb_out.active
    ws_out.title = "Lark&Ramp_total"
    for i, h in enumerate(LEGACY_TOTAL_HEADERS):
        ws_out.cell(row=1, column=i+2, value=h)
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, header in enumerate(LEGACY_TOTAL_HEADERS, start=2):
            ws_out.cell(row=row_idx, column=col_idx, value=row.get(header, ""))
    print(f"正在保存至 {output_file} ...")
    wb_out.save(output_file)
    wb_out.close()
    print("保存成功！")
    return rows

if __name__ == "__main__":
    # 请将 'input.xlsx' 替换为您实际的工作簿路径
    # 运行后会生成 'output_Lark_Ramp_total.xlsx'
    process_workbook('input.xlsx', 'output_Lark_Ramp_total.xlsx')