"""PHP language plugin — phpstan + tree-sitter + Laravel-aware hooks."""

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages.php import test_coverage as _test_coverage_mod


PHP_ZONE_RULES = [
    ZoneRule(Zone.GENERATED, ["/database/migrations/", "/storage/", "/bootstrap/cache/"]),
    ZoneRule(Zone.TEST, [
        "/tests/", "Test.php", "TestCase.php",
        "/factories/", "Pest.php",
    ]),
    ZoneRule(Zone.CONFIG, [
        "/config/", "composer.json", ".env", ".env.example",
        "phpunit.xml", "phpstan.neon", "webpack.mix.js", "vite.config.js",
    ]),
    ZoneRule(Zone.SCRIPT, [
        "artisan",
        "/database/seeders/",
    ]),
] + COMMON_ZONE_RULES


PHP_ENTRY_PATTERNS = [
    "routes/",
    "app/Http/Controllers/",
    "app/Http/Middleware/",
    "app/Http/Requests/",
    "app/Console/Commands/",
    "app/Providers/",
    "app/Jobs/",
    "app/Listeners/",
    "app/Mail/",
    "app/Notifications/",
    "app/Policies/",
    "app/Events/",
    "app/Observers/",
    "app/Rules/",
    "app/Casts/",
    "app/Exceptions/",
    "app/Models/",
    "app/Enums/",
    "app/Actions/",
    "app/Filament/",
    "app/Livewire/",
    "app/View/Components/",
    "tests/",
    "Test.php",
    "config/",
    "database/migrations/",
    "database/seeders/",
    "database/factories/",
    "resources/views/",
    "bootstrap/",
    "public/",
    "lang/",
]


generic_tool_lang(
    name="php",
    extensions=[".php"],
    tools=[
        {
            "label": "phpstan",
            "cmd": "phpstan analyse --error-format=json --no-progress",
            "fmt": "phpstan",
            "id": "phpstan_error",
            "tier": 2,
            "accepted_exit_codes": [0, 1],
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    exclude=[
        "vendor", "storage", "bootstrap/cache", "node_modules",
        "_ide_helper.php", "_ide_helper_models.php", ".phpstorm.meta.php",
    ],
    depth="shallow",
    detect_markers=["composer.json"],
    zone_rules=PHP_ZONE_RULES,
    test_coverage_module=_test_coverage_mod,
    entry_patterns=PHP_ENTRY_PATTERNS,
)
