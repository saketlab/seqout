# copy of python/src/seqout/constants.py COUNTRY_CODE_MAP. python/tests/test_country_codes.py fails if they drift
#' @noRd
.country_names <- c(
  AFG = "Afghanistan",
  ALB = "Albania",
  DZA = "Algeria",
  AND = "Andorra",
  AGO = "Angola",
  ATG = "Antigua and Barbuda",
  ARG = "Argentina",
  ARM = "Armenia",
  AUS = "Australia",
  AUT = "Austria",
  AZE = "Azerbaijan",
  BHS = "Bahamas",
  BHR = "Bahrain",
  BGD = "Bangladesh",
  BRB = "Barbados",
  BLR = "Belarus",
  BEL = "Belgium",
  BLZ = "Belize",
  BEN = "Benin",
  BTN = "Bhutan",
  BOL = "Bolivia",
  BIH = "Bosnia and Herzegovina",
  BWA = "Botswana",
  BRA = "Brazil",
  BRN = "Brunei Darussalam",
  BGR = "Bulgaria",
  BFA = "Burkina Faso",
  BDI = "Burundi",
  CPV = "Cabo Verde",
  KHM = "Cambodia",
  CMR = "Cameroon",
  CAN = "Canada",
  CAF = "Central African Republic",
  TCD = "Chad",
  CHL = "Chile",
  CHN = "China",
  COL = "Colombia",
  COM = "Comoros",
  COG = "Congo",
  COD = "Democratic Republic of the Congo",
  CRI = "Costa Rica",
  CIV = "C\u00f4te d'Ivoire",
  HRV = "Croatia",
  CUB = "Cuba",
  CYP = "Cyprus",
  CZE = "Czechia",
  DNK = "Denmark",
  DJI = "Djibouti",
  DMA = "Dominica",
  DOM = "Dominican Republic",
  ECU = "Ecuador",
  EGY = "Egypt",
  SLV = "El Salvador",
  GNQ = "Equatorial Guinea",
  ERI = "Eritrea",
  EST = "Estonia",
  SWZ = "Eswatini",
  ETH = "Ethiopia",
  FJI = "Fiji",
  FIN = "Finland",
  FRA = "France",
  GAB = "Gabon",
  GMB = "Gambia",
  GEO = "Georgia",
  DEU = "Germany",
  GHA = "Ghana",
  GRC = "Greece",
  GRD = "Grenada",
  GTM = "Guatemala",
  GIN = "Guinea",
  GNB = "Guinea-Bissau",
  GUY = "Guyana",
  HTI = "Haiti",
  HND = "Honduras",
  HUN = "Hungary",
  ISL = "Iceland",
  IND = "India",
  IDN = "Indonesia",
  IRN = "Iran",
  IRQ = "Iraq",
  IRL = "Ireland",
  ISR = "Israel",
  ITA = "Italy",
  JAM = "Jamaica",
  JPN = "Japan",
  JOR = "Jordan",
  KAZ = "Kazakhstan",
  KEN = "Kenya",
  KIR = "Kiribati",
  PRK = "North Korea",
  KOR = "South Korea",
  KWT = "Kuwait",
  KGZ = "Kyrgyzstan",
  LAO = "Laos",
  LVA = "Latvia",
  LBN = "Lebanon",
  LSO = "Lesotho",
  LBR = "Liberia",
  LBY = "Libya",
  LIE = "Liechtenstein",
  LTU = "Lithuania",
  LUX = "Luxembourg",
  MDG = "Madagascar",
  MWI = "Malawi",
  MYS = "Malaysia",
  MDV = "Maldives",
  MLI = "Mali",
  MLT = "Malta",
  MHL = "Marshall Islands",
  MRT = "Mauritania",
  MUS = "Mauritius",
  MEX = "Mexico",
  FSM = "Federated States of Micronesia",
  MDA = "Moldova",
  MCO = "Monaco",
  MNG = "Mongolia",
  MNE = "Montenegro",
  MAR = "Morocco",
  MOZ = "Mozambique",
  MMR = "Myanmar",
  NAM = "Namibia",
  NRU = "Nauru",
  NPL = "Nepal",
  NLD = "Netherlands",
  NZL = "New Zealand",
  NIC = "Nicaragua",
  NER = "Niger",
  NGA = "Nigeria",
  MKD = "North Macedonia",
  NOR = "Norway",
  OMN = "Oman",
  PAK = "Pakistan",
  PLW = "Palau",
  PAN = "Panama",
  PNG = "Papua New Guinea",
  PRY = "Paraguay",
  PER = "Peru",
  PHL = "Philippines",
  POL = "Poland",
  PRT = "Portugal",
  QAT = "Qatar",
  ROU = "Romania",
  RUS = "Russian Federation",
  RWA = "Rwanda",
  KNA = "Saint Kitts and Nevis",
  LCA = "Saint Lucia",
  VCT = "Saint Vincent and the Grenadines",
  WSM = "Samoa",
  SMR = "San Marino",
  STP = "Sao Tome and Principe",
  SAU = "Saudi Arabia",
  SEN = "Senegal",
  SRB = "Serbia",
  SYC = "Seychelles",
  SLE = "Sierra Leone",
  SGP = "Singapore",
  SVK = "Slovakia",
  SVN = "Slovenia",
  SLB = "Solomon Islands",
  SOM = "Somalia",
  ZAF = "South Africa",
  SSD = "South Sudan",
  ESP = "Spain",
  LKA = "Sri Lanka",
  SDN = "Sudan",
  SUR = "Suriname",
  SWE = "Sweden",
  CHE = "Switzerland",
  SYR = "Syrian Arab Republic",
  TJK = "Tajikistan",
  TZA = "Tanzania",
  THA = "Thailand",
  TLS = "Timor-Leste",
  TGO = "Togo",
  TON = "Tonga",
  TTO = "Trinidad and Tobago",
  TUN = "Tunisia",
  TUR = "T\u00fcrkiye",
  TKM = "Turkmenistan",
  TUV = "Tuvalu",
  UGA = "Uganda",
  UKR = "Ukraine",
  ARE = "United Arab Emirates",
  GBR = "United Kingdom",
  USA = "United States of America",
  URY = "Uruguay",
  UZB = "Uzbekistan",
  VUT = "Vanuatu",
  VEN = "Venezuela",
  VNM = "Vietnam",
  YEM = "Yemen",
  ZMB = "Zambia",
  ZWE = "Zimbabwe"
)

# ISO 3166-1 alpha-2 to alpha-3, kept apart: test_country_codes.py parses .country_names
#' @noRd
.country_alpha2_to_alpha3 <- c(
  AF = "AFG", AL = "ALB", DZ = "DZA", AD = "AND", AO = "AGO", AG = "ATG",
  AR = "ARG", AM = "ARM", AU = "AUS", AT = "AUT", AZ = "AZE", BS = "BHS",
  BH = "BHR", BD = "BGD", BB = "BRB", BY = "BLR", BE = "BEL", BZ = "BLZ",
  BJ = "BEN", BT = "BTN", BO = "BOL", BA = "BIH", BW = "BWA", BR = "BRA",
  BN = "BRN", BG = "BGR", BF = "BFA", BI = "BDI", CV = "CPV", KH = "KHM",
  CM = "CMR", CA = "CAN", CF = "CAF", TD = "TCD", CL = "CHL", CN = "CHN",
  CO = "COL", KM = "COM", CG = "COG", CD = "COD", CR = "CRI", CI = "CIV",
  HR = "HRV", CU = "CUB", CY = "CYP", CZ = "CZE", DK = "DNK", DJ = "DJI",
  DM = "DMA", DO = "DOM", EC = "ECU", EG = "EGY", SV = "SLV", GQ = "GNQ",
  ER = "ERI", EE = "EST", SZ = "SWZ", ET = "ETH", FJ = "FJI", FI = "FIN",
  FR = "FRA", GA = "GAB", GM = "GMB", GE = "GEO", DE = "DEU", GH = "GHA",
  GR = "GRC", GD = "GRD", GT = "GTM", GN = "GIN", GW = "GNB", GY = "GUY",
  HT = "HTI", HN = "HND", HU = "HUN", IS = "ISL", IN = "IND", ID = "IDN",
  IR = "IRN", IQ = "IRQ", IE = "IRL", IL = "ISR", IT = "ITA", JM = "JAM",
  JP = "JPN", JO = "JOR", KZ = "KAZ", KE = "KEN", KI = "KIR", KP = "PRK",
  KR = "KOR", KW = "KWT", KG = "KGZ", LA = "LAO", LV = "LVA", LB = "LBN",
  LS = "LSO", LR = "LBR", LY = "LBY", LI = "LIE", LT = "LTU", LU = "LUX",
  MG = "MDG", MW = "MWI", MY = "MYS", MV = "MDV", ML = "MLI", MT = "MLT",
  MH = "MHL", MR = "MRT", MU = "MUS", MX = "MEX", FM = "FSM", MD = "MDA",
  MC = "MCO", MN = "MNG", ME = "MNE", MA = "MAR", MZ = "MOZ", MM = "MMR",
  "NA" = "NAM", NR = "NRU", NP = "NPL", NL = "NLD", NZ = "NZL", NI = "NIC",
  NE = "NER", NG = "NGA", MK = "MKD", NO = "NOR", OM = "OMN", PK = "PAK",
  PW = "PLW", PA = "PAN", PG = "PNG", PY = "PRY", PE = "PER", PH = "PHL",
  PL = "POL", PT = "PRT", QA = "QAT", RO = "ROU", RU = "RUS", RW = "RWA",
  KN = "KNA", LC = "LCA", VC = "VCT", WS = "WSM", SM = "SMR", ST = "STP",
  SA = "SAU", SN = "SEN", RS = "SRB", SC = "SYC", SL = "SLE", SG = "SGP",
  SK = "SVK", SI = "SVN", SB = "SLB", SO = "SOM", ZA = "ZAF", SS = "SSD",
  ES = "ESP", LK = "LKA", SD = "SDN", SR = "SUR", SE = "SWE", CH = "CHE",
  SY = "SYR", TJ = "TJK", TZ = "TZA", TH = "THA", TL = "TLS", TG = "TGO",
  TO = "TON", TT = "TTO", TN = "TUN", TR = "TUR", TM = "TKM", TV = "TUV",
  UG = "UGA", UA = "UKR", AE = "ARE", GB = "GBR", US = "USA", UY = "URY",
  UZ = "UZB", VU = "VUT", VE = "VEN", VN = "VNM", YE = "YEM", ZM = "ZMB",
  ZW = "ZWE"
)

#' @noRd
.country_alpha3_to_alpha2 <- stats::setNames(
  names(.country_alpha2_to_alpha3),
  unname(.country_alpha2_to_alpha3)
)

#' @noRd
.country_name_aliases <- c(
  "united states" = "USA",
  "us" = "USA",
  "u.s." = "USA",
  "u.s.a." = "USA",
  "uk" = "GBR",
  "britain" = "GBR",
  "great britain" = "GBR",
  "russia" = "RUS",
  "turkey" = "TUR",
  "czech republic" = "CZE",
  "ivory coast" = "CIV",
  "taiwan" = "TW",
  "twn" = "TW",
  "hong kong" = "HK",
  "hkg" = "HK"
)

#' Normalize an alpha-2 code, alpha-3 code, or country name to alpha-2
#' @noRd
.normalize_country_alpha2 <- function(code) {
  raw <- trimws(as.character(code)[1])
  up <- toupper(raw)
  if (up %in% names(.country_alpha3_to_alpha2)) {
    return(unname(.country_alpha3_to_alpha2[[up]]))
  }
  if (up %in% c("TWN", "HKG")) {
    return(unname(.country_name_aliases[[tolower(up)]]))
  }
  if (nchar(up) != 2L) {
    found <- country_name_to_code(raw, alpha2 = TRUE)
    if (!is.na(found)) {
      return(found)
    }
  }
  up
}

#' Convert between country names and ISO 3166-1 codes
#'
#' `country_code_to_name()` accepts both ISO 3166-1 alpha-3 codes (e.g. `"IND"`)
#' and alpha-2 codes (e.g. `"IN"`), case-insensitively. `country_name_to_code()`
#' matches case-insensitively with common short aliases (e.g. `"United States"`,
#' `"UK"`, `"Russia"`) and returns alpha-3 codes by default, or alpha-2 when
#' `alpha2 = TRUE`. Unrecognized entries return `NA`.
#'
#' @param code,name Character vectors of country codes (`"IN"`, `"IND"`) or
#'   country names (e.g. `"India"`).
#' @param alpha2 Logical. When `TRUE`, `country_name_to_code()` returns
#'   ISO 3166-1 alpha-2 codes (e.g. `"IN"`) instead of alpha-3 (`"IND"`).
#'
#' @return A character vector the length of the input, `NA` where there is no
#'   match.
#'
#' @export
#' @examples
#' CountryCodeToName(c("IND", "US", "XYZ"))
#' CountryNameToCode("India")
#' CountryNameToCode("United States", alpha2 = TRUE)
country_code_to_name <- function(code) {
  keys <- toupper(trimws(as.character(code)))
  two <- !is.na(keys) & nchar(keys) == 2L
  if (any(two)) {
    keys[two] <- unname(.country_alpha2_to_alpha3[keys[two]])
  }
  unname(.country_names[keys])
}

#' @rdname country_code_to_name
#' @export
country_name_to_code <- function(name, alpha2 = FALSE) {
  if (!rlang::is_bool(alpha2)) {
    cli::cli_abort("{.arg alpha2} must be {.code TRUE} or {.code FALSE}.")
  }
  cleaned <- trimws(as.character(name))
  low <- tolower(cleaned)
  lower_names <- tolower(unname(.country_names))
  idx <- match(low, lower_names)
  codes <- ifelse(is.na(idx), NA_character_, names(.country_names)[idx])
  miss <- is.na(codes) & !is.na(low)
  if (any(miss)) {
    alias_hit <- unname(.country_name_aliases[low[miss]])
    codes[miss] <- alias_hit
  }
  if (!alpha2) {
    # two-letter alias-only entries (TW, HK) have no alpha-3 in .country_names
    codes[!is.na(codes) & nchar(codes) == 2L] <- NA_character_
    return(codes)
  }
  out <- codes
  three <- !is.na(codes) & nchar(codes) == 3L
  out[three] <- unname(.country_alpha3_to_alpha2[codes[three]])
  out
}
