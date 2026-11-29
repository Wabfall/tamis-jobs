"""Suggestion catalogues of the UI; no choice is added to the profile."""
from src import places
from src.i18n import lazy

# Stored value, label, aliases. Categories serve search and per-family
# suggestions with no model call or external service. A category's name is
# its id: the page translates it for display.
_CATEGORIES = {
    "Languages": ("Python|python", "SQL|sql", "JavaScript|javascript|js", "TypeScript|typescript|ts", "Java|java", "Go|go|golang", "Rust|rust", "C#|c#|csharp", "C++|c++|cpp", "PHP|php", "Ruby|ruby", "Kotlin|kotlin", "Swift|swift", "R|r", "Scala|scala", "Bash|bash|shell"),
    "Frameworks": ("React|react|reactjs", "Vue.js|vue|vuejs", "Angular|angular", "Next.js|next.js|nextjs", "Node.js|node.js|nodejs", "Django|django", "FastAPI|fastapi", "Flask|flask", "Spring Boot|spring boot|spring", ".NET|.net|dotnet", "Laravel|laravel", "Ruby on Rails|rails|ruby on rails", "React Native|react native", "Flutter|flutter", "Tailwind CSS|tailwind css|tailwind", "Docusaurus|docusaurus"),
    "Databases": ("PostgreSQL|postgresql|postgres", "MySQL|mysql", "MongoDB|mongodb|mongo", "Redis|redis", "Elasticsearch|elasticsearch|elastic", "SQLite|sqlite", "ClickHouse|clickhouse"),
    "Data": ("dbt|dbt", "Airflow|airflow|apache airflow", "Spark|spark|apache spark|pyspark", "Kafka|kafka|apache kafka", "BigQuery|bigquery|google bigquery", "Snowflake|snowflake", "Databricks|databricks", "Fivetran|fivetran", "Dagster|dagster", "DuckDB|duckdb", "pandas|pandas", "Power BI|power bi|powerbi", "Tableau|tableau", "Looker|looker", "Apache Flink|apache flink|flink", "Data contracts|data contracts|contrats de donnees", "ETL|etl", "ELT|elt", "Streaming|streaming", "Data modelling|modelisation|modeling|modelling", "Alerting|alerting"),
    "Cloud & infrastructure": ("AWS|aws|amazon web services", "Google Cloud|gcp|google cloud", "Azure|azure|microsoft azure", "Docker|docker", "Kubernetes|kubernetes|k8s", "Terraform|terraform", "Ansible|ansible", "Linux|linux", "Git|git", "GitHub Actions|github actions", "GitLab CI|gitlab ci", "Jenkins|jenkins", "Prometheus|prometheus", "Grafana|grafana"),
    "ML & AI": ("PyTorch|pytorch", "TensorFlow|tensorflow", "scikit-learn|scikit-learn|sklearn", "MLflow|mlflow", "Hugging Face|hugging face|huggingface", "LangChain|langchain", "LlamaIndex|llamaindex", "RAG|rag", "OpenAI API|openai api", "LLM APIs|apis llm|llm api|llm apis", "Prompt engineering|prompt engineering", "Automation|automatisation|automation"),
    "Quality & security": ("pytest|pytest", "Playwright|playwright", "Cypress|cypress", "Jest|jest", "Selenium|selenium", "SonarQube|sonarqube", "OWASP|owasp", "Burp Suite|burp suite", "Wireshark|wireshark"),
    "Product & design": ("Figma|figma", "Sketch|sketch", "Jira|jira", "Notion|notion", "Miro|miro", "Amplitude|amplitude", "Mixpanel|mixpanel"),
}
TECHNOLOGIES = []
for category, rows in _CATEGORIES.items():
    for row in rows:
        label, value, *aliases = row.split("|")
        TECHNOLOGIES.append({"label": label, "value": value,
                             "aliases": aliases, "category": category})

# Working languages, named in the reader's language by the API.
LANGUAGES = {
    "fr": lazy("French"), "en": lazy("English"), "es": lazy("Spanish"),
    "it": lazy("Italian"), "de": lazy("German"), "pt": lazy("Portuguese"),
    "nl": lazy("Dutch"), "ca": lazy("Catalan"), "ar": lazy("Arabic"),
    "zh": lazy("Chinese"), "ja": lazy("Japanese"), "ko": lazy("Korean"),
    "pl": lazy("Polish"), "ru": lazy("Russian"), "uk": lazy("Ukrainian"),
    "sv": lazy("Swedish"), "da": lazy("Danish"), "no": lazy("Norwegian"),
    "fi": lazy("Finnish"), "el": lazy("Greek"), "tr": lazy("Turkish"),
    "hi": lazy("Hindi"), "ro": lazy("Romanian"), "cs": lazy("Czech"),
}


def city_options(names, language=None):
    """Human labels of the cities present in the finance settings only."""
    choices = []
    for name in names:
        place = places.locate(name)
        label = name.replace("_", " ").replace("-", " ").title()
        if place is not None and place.kind == "city":
            country = places.country_name(place.country, language)
            label = f"{place.name}, {country}"
            if place.country == "FR":
                label = f"{place.label}, {country}"
        choices.append({"value": name, "label": label})
    return choices

# A useful starting list even before the account has collected its first offer.
# No remote directory, tracking or model call is needed to suggest an employer.
COMPANIES = (
    "Decathlon", "Deezer", "Spotify", "Ubisoft", "Doctolib", "BlaBlaCar",
    "Back Market", "Qonto", "Alan", "Mirakl", "Datadog", "OVHcloud",
    "Mistral AI", "Hugging Face", "Airbus", "Thales", "Orange", "SNCF",
    "Capgemini", "Sopra Steria", "Accenture", "Google", "Microsoft",
    "Amazon", "Apple", "Netflix", "Salesforce", "Snowflake", "Databricks",
    "GitLab", "Elastic", "Canonical", "Veepee", "Leboncoin", "Contentsquare",
)
