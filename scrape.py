import requests
from bs4 import BeautifulSoup
import csv
import time
import json

BASE_URL = "https://www.ambitionbox.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.6 Safari/605.1.15",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Referer": "https://www.google.com/"
}

DEBUG = True

# Step 1: Get company links from listing page
def get_company_links(page):
    url = f"{BASE_URL}/list-of-companies?page={page}"
    response = requests.get(url, headers=HEADERS)
    if response.status_code != 200:
        print(f"Failed to fetch listing page {page}: {response.status_code}")
        return []
    soup = BeautifulSoup(response.text, "html.parser")

    companies = []

    cards = soup.find_all("div", class_="companyCardWrapper")

    for i, card in enumerate(cards, start=1):
        name = None
        link = None

        # Prefer structured meta tags if present
        meta_name = card.find("meta", attrs={"itemprop": "name"})
        meta_url = card.find("meta", attrs={"itemprop": "url"})

        if meta_name and meta_name.get("content"):
            name = meta_name["content"].strip()

        if meta_url and meta_url.get("content"):
            link = meta_url["content"].strip()

        # Fallbacks
        if not name:
            h2 = card.find("h2")
            if h2 and h2.get("title"):
                name = h2.get("title").strip()
            elif h2:
                name = h2.text.strip()

        if not link:
            a = card.find("a", href=True)
            if a:
                href = a.get("href")
                if href.startswith("/"):
                    link = BASE_URL + href
                else:
                    link = href

        if not name:
            if DEBUG:
                print(f"[listing] card #{i}: missing name, skipping")
            continue

        if not link:
            if DEBUG:
                print(f"[listing] {name}: missing link, skipping")
            continue

        companies.append({"name": name, "link": link})

    return companies


# Step 2: Extract details from company page
def get_company_details(url):
    response = requests.get(url, headers=HEADERS)
    if response.status_code != 200:
        print(f"Failed to fetch company page {url}: {response.status_code}")
        return None
    soup = BeautifulSoup(response.text, "html.parser")

    def safe_extract(selector):
        return selector.text.strip() if selector else "N/A"

    try:
        # Try to extract structured data from JSON-LD first
        name = None
        rating = "N/A"
        reviews = "N/A"
        industry = "N/A"
        description = "N/A"
        ratings_dict = {}

        scripts = soup.find_all("script", type="application/ld+json")
        for s in scripts:
            try:
                payload = json.loads(s.string)
            except Exception:
                continue

            # payload may be a list or dict
            items = payload if isinstance(payload, list) else [payload]

            for item in items:
                if not isinstance(item, dict):
                    continue
                t = item.get("@type", "")
                if t and (t.lower() == "organization" or "Organization" in t):
                    if not name:
                        name = item.get("name") or name
                if t and (t.lower() == "employeraggregaterating" or t.lower() == "aggregateRating" or "AggregateRating" in t):
                    rating = item.get("ratingValue", rating)
                    reviews = item.get("ratingCount", reviews)

        # Fallback to visible selectors
        if not name:
            h1 = soup.find("h1")
            if h1:
                name = h1.text.strip()

        # Prefer the embedded page JSON (SSR) which contains 'allSections' (about section)
        page_text = response.text

        def _extract_allsections_array(text):
            key = '"allSections"'
            idx = text.find(key)
            if idx == -1:
                return None
            arr_start = text.find('[', idx)
            if arr_start == -1:
                return None
            depth = 0
            end = None
            for i in range(arr_start, len(text)):
                if text[i] == '[':
                    depth += 1
                elif text[i] == ']':
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            if end is None:
                return None
            return text[arr_start:end+1]

        allsections_json = None
        arr_text = _extract_allsections_array(page_text)
        if DEBUG:
            print(f"[debug] arr_text found: {bool(arr_text)}")
            if arr_text:
                print(f"[debug] arr_text length: {len(arr_text)}")

        if arr_text:
            try:
                allsections_json = json.loads(arr_text)
                if DEBUG:
                    print(f"[debug] parsed allSections count: {len(allsections_json) if isinstance(allsections_json, list) else 'not-list'}")
            except Exception:
                # sometimes the JSON is wrapped inside a JS object with trailing commas; try to sanitize minimally
                try:
                    import re
                    cleaned = re.sub(r',\s*\]', ']', arr_text)
                    cleaned = re.sub(r',\s*\}', '}', cleaned)
                    allsections_json = json.loads(cleaned)
                except Exception:
                    allsections_json = None

        if allsections_json:
            for sec in allsections_json:
                try:
                    template = sec.get('templateType', '') or ''
                    title = sec.get('sectionName', '') or ''
                    if template == 'about' or title.lower().startswith('about'):
                        data = sec.get('data', {}) or {}
                        raw = data.get('description') or ''
                        if raw:
                            description = BeautifulSoup(raw, 'html.parser').get_text(separator=' ', strip=True)
                            if DEBUG:
                                print('[debug] description extracted from allSections (about)')

                        add = data.get('additionalData', {}) or {}
                        prim = add.get('primaryIndustry') or []
                        if prim and isinstance(prim, list) and len(prim) > 0:
                            industry = prim[0].get('name') or industry
                            if DEBUG:
                                print('[debug] industry extracted from allSections.primaryIndustry:', industry)
                        # also check secondaryIndustry
                        secind = add.get('secondaryIndustry') or []
                        if (not industry or industry == 'N/A') and secind and isinstance(secind, list) and len(secind) > 0:
                            industry = secind[0].get('name') or industry
                        break
                except Exception:
                    continue

        # If allSections didn't yield description/industry, try multiple visible-content fallbacks
        # Prefer visible content over meta/SEO
        if (description == 'N/A' or not description):
            # candidate CSS class/id patterns commonly used for about/summary blocks
            import re
            desc_selectors = [
                ("div", {"class": re.compile(r"about|company[-_ ]?about|about-section|overview|companyDescription|comp-desc|ab_description|about__content", re.I)}),
                ("section", {"class": re.compile(r"about|overview|company[-_ ]?about", re.I)}),
                ("div", {"id": re.compile(r"about|overview", re.I)}),
                ("p", {"class": re.compile(r"desc|description|about", re.I)}),
                ("div", {"itemprop": "description"}),
            ]

            found_desc = None
            for tag, attrs in desc_selectors:
                try:
                    node = soup.find(tag, attrs=attrs)
                except Exception:
                    node = None
                if node and node.get_text(strip=True):
                    text = node.get_text(separator=' ', strip=True)
                    # filter out generic SEO lines
                    if text and not re.search(r'Get an inside look of|culture, pay, reviews|peer comparison', text, re.I):
                        found_desc = text
                        if DEBUG:
                            print(f"[debug] description extracted from visible selector: <{tag} {attrs}>")
                        break

            if found_desc:
                description = found_desc

        # For industry, try visible selectors beyond allSections
        if industry == 'N/A' or not industry:
            import re
            # common class name patterns for industry labels/links
            ind_selectors = [
                ("a", {"class": re.compile(r"industry", re.I)}),
                ("span", {"class": re.compile(r"industry|industry-name", re.I)}),
                ("div", {"class": re.compile(r"company[-_ ]?info|company[-_ ]?details|company-meta", re.I)}),
                ("li", {"class": re.compile(r"company-meta|meta-item", re.I)}),
            ]

            found_ind = None
            for tag, attrs in ind_selectors:
                try:
                    nodes = soup.find_all(tag, attrs=attrs)
                except Exception:
                    nodes = []
                for n in nodes:
                    text = n.get_text(separator=' ', strip=True)
                    if text and not re.search(r'Industry Average', text, re.I):
                        # prefer short names (avoid large paragraphs)
                        if len(text) < 100:
                            found_ind = text
                            if DEBUG:
                                print(f"[debug] industry extracted from visible selector: <{tag} {attrs}> -> {text}")
                            break
                if found_ind:
                    break

            # Label-based heuristic: find 'Industry' label and grab adjacent text/link
            if not found_ind:
                import re
                label_nodes = soup.find_all(text=re.compile(r'Industry', re.I))
                for ln in label_nodes:
                    parent = ln.parent
                    if parent:
                        # check siblings and descendants for candidate text
                        sib = parent.find_next_sibling()
                        if sib:
                            t = sib.get_text(separator=' ', strip=True)
                            if t and not re.search(r'Industry Average', t, re.I):
                                found_ind = t
                                break
                        # check within parent container
                        link = parent.find('a')
                        if link:
                            t = link.get_text(strip=True)
                            if t and not re.search(r'Industry Average', t, re.I):
                                found_ind = t
                                break

            if found_ind:
                # filter out explanatory placeholders
                if re.search(r'refers to|Industry Average|calculated|Primary industry', found_ind, re.I):
                    if DEBUG:
                        print('[debug] discarded found industry as placeholder:', found_ind)
                else:
                    # prefer short, phrase-like industry names
                    if len(found_ind) <= 80 and not re.search(r'[\.\?\n]{2,}', found_ind):
                        industry = found_ind
                    else:
                        if DEBUG:
                            print('[debug] discarded found industry due to length/format:', found_ind)

        # normalize / filter out non-industry fallback text
        if industry and isinstance(industry, str) and 'Industry Average' in industry:
            industry = 'N/A'

        # If still not found, try visible label-based selectors (look for the word 'Industry' and extract nearby text)
        if industry == 'N/A' or not industry:
            import re
            label_nodes = soup.find_all(text=re.compile(r'Industry', re.I))
            for ln in label_nodes:
                parent = ln.parent
                # look for the next sibling text or link
                if parent:
                    # check sibling links/spans
                    sib = parent.find_next_sibling()
                    if sib and sib.get_text(strip=True):
                        industry = sib.get_text(strip=True)
                        break
                    # sometimes it's parent->parent
                    pp = parent.parent
                    if pp:
                        link = pp.find('a')
                        if link and link.get_text(strip=True):
                            industry = link.get_text(strip=True)
                            break

        # normalize / filter out non-industry fallback text
        if industry and isinstance(industry, str) and 'Industry Average' in industry:
            industry = 'N/A'

        # As a last fallback, meta description (SEO) — avoid this if we've found the about text
        if (description == 'N/A' or not description) and (soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})):
            meta_desc = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
            if meta_desc and meta_desc.get("content"):
                description = meta_desc["content"].strip()

        # Ratings breakdown (if present)

        rating_blocks = soup.find_all("div", class_=lambda c: c and "rating-item" in c)
        for block in rating_blocks:
            try:
                key_el = block.find("span", class_=lambda c: c and "title" in c)
                val_el = block.find("span", class_=lambda c: c and "value" in c)
                if key_el and val_el:
                    k = key_el.text.strip()
                    v = val_el.text.strip()
                    ratings_dict[k] = v
            except Exception:
                continue

        # Final sanity
        if not name:
            if DEBUG:
                print(f"[details] Failed to extract name from {url}")
            return None

        return {
            "name": name,
            "rating": rating,
            "reviews": reviews,
            "industry": industry,
            "description": description,
            "ratings": ratings_dict
        }

    except Exception as e:
        return None


# Step 3: Main pipeline
def main():
    all_data = []

    for page in range(1, 6):  # first 5 pages
        print(f"Scraping page {page}...")
        companies = get_company_links(page)

        for company in companies:
            print(f"Visiting: {company['name']}")

            details = get_company_details(company["link"])

            if details:
                row = {
                    "Company Name": details["name"],
                    "Rating": details["rating"],
                    "Reviews": details["reviews"],
                    "Industry": details["industry"],
                    "Description": details["description"],
                    "Profile URL": company["link"]
                }

                # Flatten ratings
                for k, v in details["ratings"].items():
                    row[k] = v

                all_data.append(row)

            time.sleep(2)  # IMPORTANT: delay

    # Save CSV
    if not all_data:
        print("No data collected. Check selectors or network. Exiting without writing CSV.")
        return

    keys = all_data[0].keys()

    with open("companies.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(all_data)

    print("Done! Data saved to companies.csv")


if __name__ == "__main__":
    main()