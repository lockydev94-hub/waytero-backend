"""destination system — places we drive to, linked to tours and cab pricing

Revision ID: 0119
Revises: 0118
Create Date: 2026-11-29

Doc Ref: Docs/23_Destination_System/PLAN.md

A `destination` is an out-of-town place (Puri, Konark, Chilika, Daringbadi…)
with geography, travel distance from Bhubaneswar, editorial content and media.
It is deliberately separate from `places`, which stays the pickup-point
registry (airport, railway station, city landmarks) behind PLACE_CABS pages.

Prices are never stored here. The destination page quotes the cab engine with
`distance_from_bhubaneswar_km`, exactly like the route pages and checkout.

Seeds nine real Odisha destinations from the existing tour-package catalogue:
cover images come from the linked packages' Cloudinary media, tour links from
the package destination text, and cab-route links from the corridor the route
already sells. No new copy claims supply outside Bhubaneswar.
"""

import sqlalchemy as sa
from alembic import op

revision = "0119"
down_revision = "0118"
branch_labels = None
depends_on = None


DESTINATIONS = [
    {
        "slug": "puri",
        "name": "Puri",
        "kind": "TEMPLE",
        "city_id": 4,
        "district": "Puri",
        "local_area": "Grand Road & Swargadwar",
        "latitude": 19.8135,
        "longitude": 85.8312,
        "distance_km": 63.0,
        "drive_minutes": 90,
        "tagline": "Jagannath's town, the golden beach and the Rath Yatra",
        "summary": "One of India's four Char Dham towns, Puri pairs the 12th-century Jagannath Temple with a long Bay of Bengal beach — the easiest sacred-and-sea escape from Bhubaneswar.",
        "description": (
            "Puri is one of India's four Char Dham towns and home to the Jagannath Temple, "
            "whose 12th-century spire dominates the old town. The temple's annual Rath Yatra — "
            "when the deities ride three towering wooden chariots down the Grand Road — draws "
            "pilgrims from across the country. Non-Hindu visitors cannot enter the temple, but "
            "the Raghurajpur artist village, the beach at Swargadwar and the Sun Temple at Konark "
            "are open to everyone.\n\n"
            "The town is the natural second stop on any Odisha itinerary: 63 km and roughly "
            "90 minutes from Bhubaneswar on NH-316, with the coastal road continuing north to "
            "Konark. WayTero drives you door to door, waits while you do darshan, or builds Puri "
            "into a multi-day tour with Konark and Chilika."
        ),
        "best_time": "October to February; Rath Yatra falls in June–July",
        "ideal_duration": "Full day, or 2 days with Konark",
        "seo_title": "Puri Cabs & Tour Packages from Bhubaneswar",
        "seo_description": (
            "Book a cab to Puri from Bhubaneswar — 63 km, about 90 minutes. Fixed outstation "
            "fares, self-drive cars and Puri tour packages with Konark and Chilika."
        ),
        "seo_keywords": "puri cab, bhubaneswar to puri taxi, puri tour package, jagannath temple puri, puri beach cab",
        "cover_package_slug": "jagannath-dham-bhubaneswar-to-puri",
        "package_slugs": [
            "jagannath-dham-bhubaneswar-to-puri",
            "golden-triangle-of-odisha",
            "jagannath-puri-spiritual-getaway",
            "complete-odisha-grand-tour",
        ],
        "route_slugs": ["bhubaneswar-to-puri"],
        "highlights": [
            {
                "title": "Jagannath Temple",
                "text": "The 12th-century Char Dham shrine and its Grand Road, busiest during the Rath Yatra.",
            },
            {
                "title": "Puri Beach & Swargadwar",
                "text": "A long, open Bay of Bengal beach with sunrise walks and local food stalls.",
            },
            {
                "title": "Raghurajpur artist village",
                "text": "Pattachitra painters and palm-leaf engravers, 12 km from town on the Konark road.",
            },
        ],
    },
    {
        "slug": "konark",
        "name": "Konark",
        "kind": "HERITAGE",
        "city_id": 4,
        "district": "Puri",
        "local_area": "Konark, Marine Drive",
        "latitude": 19.8876,
        "longitude": 86.0945,
        "distance_km": 65.3,
        "drive_minutes": 100,
        "tagline": "The 13th-century Sun Temple, a UNESCO World Heritage Site",
        "summary": "A colossal stone chariot for Surya, carved with 24 wheels and a thousand figures — Odisha's most famous monument, 100 minutes from Bhubaneswar.",
        "description": (
            "The Sun Temple at Konark is Odisha's best-known monument and a UNESCO World "
            "Heritage Site. Built around 1250 CE as a stone chariot for Surya, it carries 24 "
            "carved wheels, horses, dancers and friezes across every surface; the audience hall "
            "still stands while the main tower collapsed centuries ago. Chandrabhaga beach and "
            "the Ramachandi temple make the drive worth a full morning.\n\n"
            "Konark is 65 km from Bhubaneswar — about 100 minutes along the Marine Drive coastal "
            "road — and pairs naturally with Puri, 35 km further south. A WayTero cab can leave "
            "at dawn for the temple's east-facing light, wait, and bring you back the same day."
        ),
        "best_time": "November to February; early morning for the east façade",
        "ideal_duration": "Half day, or a full day with Puri",
        "seo_title": "Konark Sun Temple Cabs & Tours from Bhubaneswar",
        "seo_description": (
            "Cab to Konark Sun Temple from Bhubaneswar — 65 km, about 100 minutes. Live "
            "outstation fares, waiting allowance and Konark–Puri day tours."
        ),
        "seo_keywords": "konark cab, bhubaneswar to konark taxi, sun temple konark, konark puri tour, konark day trip",
        "cover_package_slug": "golden-triangle-of-odisha",
        "package_slugs": [
            "golden-triangle-of-odisha",
            "jagannath-puri-spiritual-getaway",
            "complete-odisha-grand-tour",
        ],
        "route_slugs": ["bhubaneswar-to-konark"],
        "highlights": [
            {
                "title": "Sun Temple",
                "text": "The carved stone chariot, its 24 wheels and the surviving audience hall.",
            },
            {
                "title": "Chandrabhaga Beach",
                "text": "A quiet beach beside the temple, good for a sunset stop.",
            },
            {
                "title": "Ramachandi Temple",
                "text": "A small coastal shrine at the mouth of the Kushabhadra.",
            },
        ],
    },
    {
        "slug": "chilika-lake",
        "name": "Chilika Lake (Satapada)",
        "kind": "LAKE",
        "city_id": 4,
        "district": "Puri",
        "local_area": "Satapada, Chilika lagoon",
        "latitude": 19.6667,
        "longitude": 85.4333,
        "distance_km": 50.0,
        "drive_minutes": 90,
        "tagline": "Asia's largest brackish lagoon — dolphins, islands and birdlife",
        "summary": "Boat out from Satapada to the Irrawaddy dolphin zone, Nalabana bird island and the Kalijai temple on Asia's largest coastal lagoon.",
        "description": (
            "Chilika is Asia's largest brackish-water lagoon, a Ramsar wetland spread across "
            "Puri, Khordha and Ganjam districts. From Satapada, boats cross to the dolphin zone "
            "at the lagoon mouth where Irrawaddy dolphins surface in small pods; Nalabana "
            "island, a bird sanctuary in winter, and the Kalijai temple are the other stops. "
            "Fishing villages, prawn gheries and migratory flocks line the shoreline.\n\n"
            "Satapada is about 50 km from Bhubaneswar — 90 minutes through Brahmagiri — and "
            "makes an easy half-day with a boat ride, or a full-day loop with Puri. Book a cab "
            "with a waiting allowance and the driver handles the jetty, parking and the return leg."
        ),
        "best_time": "November to February for dolphins and migratory birds",
        "ideal_duration": "Half day, or a full day with Puri",
        "seo_title": "Chilika Lake Cabs & Dolphin Tours from Bhubaneswar",
        "seo_description": (
            "Satapada Chilika cab from Bhubaneswar — 50 km to the dolphin jetty. Fixed fares, "
            "waiting time for the boat ride, and Chilika tour packages."
        ),
        "seo_keywords": "chilika lake cab, satapada dolphin tour, bhubaneswar to chilika taxi, chilika package",
        "cover_package_slug": "chilika-lake-dolphin-point-escape",
        "package_slugs": [
            "chilika-lake-dolphin-point-escape",
            "complete-odisha-grand-tour",
        ],
        "route_slugs": [],
        "highlights": [
            {
                "title": "Dolphin Point",
                "text": "The lagoon mouth where Irrawaddy dolphins surface, reached by boat from Satapada.",
            },
            {
                "title": "Nalabana Island",
                "text": "A winter bird sanctuary inside the lagoon — flamingos, pelicans and waders.",
            },
            {
                "title": "Kalijai Temple",
                "text": "An island shrine to the goddess Kalijai, a standard boat stop.",
            },
        ],
    },
    {
        "slug": "bhitarkanika",
        "name": "Bhitarkanika",
        "kind": "WILDLIFE",
        "city_id": 3,
        "district": "Kendrapara",
        "local_area": "Rajnagar, Bhitarkanika National Park",
        "latitude": 20.7167,
        "longitude": 86.8667,
        "distance_km": 130.0,
        "drive_minutes": 210,
        "tagline": "India's second-largest mangrove forest, crocodiles and kingfishers",
        "summary": "Tidal creeks, saltwater crocodiles and a mangrove wilderness reached by boat — an early start and a full day from Bhubaneswar.",
        "description": (
            "Bhitarkanika is India's second-largest mangrove forest, a labyrinth of tidal "
            "creeks in Kendrapara district where saltwater crocodiles bask on mudbanks and "
            "kingfishers, herons and white-bellied sea eagles work the water. The core is "
            "reached by boat from Khola or Gupti; the Dangmal interpretation centre, the "
            "Gahirmatha turtle beach and the older Rajnagar palace are on the way.\n\n"
            "It is roughly 130 km and three and a half hours from Bhubaneswar. An early start "
            "matters: boats stop by mid-afternoon and the creeks are best at high tide. A "
            "WayTero outstation cab covers the drive, waits through the boat safari and returns "
            "the same evening, or stays overnight at Dangmal."
        ),
        "best_time": "November to February; boats run best at high tide",
        "ideal_duration": "Full day, or 2 days with an overnight at Dangmal",
        "seo_title": "Bhitarkanika Cabs & Wildlife Tours from Bhubaneswar",
        "seo_description": (
            "Bhitarkanika cab from Bhubaneswar — 130 km, about 3.5 hours. Outstation fares "
            "with waiting for the boat safari, plus Bhitarkanika tour packages."
        ),
        "seo_keywords": "bhitarkanika cab, bhubaneswar to bhitarkanika taxi, bhitarkanika safari, mangrove tour odisha",
        "cover_package_slug": "bhitarkanika-mangrove-wilderness",
        "package_slugs": [
            "bhitarkanika-mangrove-wilderness",
            "complete-odisha-grand-tour",
        ],
        "route_slugs": [],
        "highlights": [
            {
                "title": "Khola–Dangmal creek",
                "text": "The boat route through the core mangrove, with crocodile and bird sightings.",
            },
            {
                "title": "Gahirmatha",
                "text": "The turtle beach and nesting ground on the park's seaward edge.",
            },
            {
                "title": "Rajnagar Palace",
                "text": "A colonial-era zamindar palace on the approach to the park.",
            },
        ],
    },
    {
        "slug": "daringbadi",
        "name": "Daringbadi",
        "kind": "HILL",
        "city_id": 1,
        "district": "Kandhamal",
        "local_area": "Daringbadi, Kandhamal hills",
        "latitude": 19.9167,
        "longitude": 84.1333,
        "distance_km": 250.0,
        "drive_minutes": 360,
        "tagline": "Odisha's Kashmir — pine forests, coffee gardens and waterfalls",
        "summary": "Pine and sal forests at 900 m, coffee and pepper gardens, and hill viewpoints that need a jacket in winter — the state's closest hill station.",
        "description": (
            "Daringbadi sits at about 900 m in the Kandhamal hills and is the closest thing "
            "Odisha has to a hill station — pine and sal forests, coffee and pepper gardens, and "
            "winter mornings that genuinely need a jacket. The viewpoints at Daringbadi, the "
            "Duduma and Putudi waterfalls, Belghar's grassland and the Mandasaru nature camp "
            "fill two easy days.\n\n"
            "The drive is about 250 km from Bhubaneswar, five to six hours through G.Udayagiri's "
            "ghat roads. This is hill driving, so an outstation cab with a driver who knows the "
            "loops is the sensible way up; self-drive rentals are available in Bhubaneswar if you "
            "prefer the wheel."
        ),
        "best_time": "October to February; monsoon for the waterfalls",
        "ideal_duration": "2 days",
        "seo_title": "Daringbadi Cabs & Hill Tours from Bhubaneswar",
        "seo_description": (
            "Daringbadi cab from Bhubaneswar — 250 km, about 6 hours. Hill-station outstation "
            "fares, waiting allowance and Daringbadi–Mandasaru tour packages."
        ),
        "seo_keywords": "daringbadi cab, bhubaneswar to daringbadi taxi, daringbadi tour package, kandhamal hills",
        "cover_package_slug": "daringbadi-hill-escape",
        "package_slugs": ["daringbadi-hill-escape"],
        "route_slugs": [],
        "highlights": [
            {
                "title": "Daringbadi viewpoint",
                "text": "The pine-covered ridge that gives the town its nickname, best at sunrise.",
            },
            {
                "title": "Duduma Falls",
                "text": "A high waterfall on the Machkund river, about an hour from town.",
            },
            {
                "title": "Mandasaru nature camp",
                "text": "Forest walks and valley views on the Kandhamal plateau.",
            },
        ],
    },
    {
        "slug": "koraput",
        "name": "Koraput & the Tribal Belt",
        "kind": "HILL",
        "city_id": 1,
        "district": "Koraput",
        "local_area": "Koraput–Jeypore–Rayagada",
        "latitude": 18.8135,
        "longitude": 82.7123,
        "distance_km": 486.6,
        "drive_minutes": 600,
        "tagline": "Eastern Ghats, coffee country and the markets of the Bonda and Paraja",
        "summary": "The gateway to Odisha's tribal belt — Jeypore, Gupteswar, the Kolab reservoir and weekly haats in the Eastern Ghats.",
        "description": (
            "Koraput is the gateway to Odisha's tribal belt: the Eastern Ghats around Jeypore, "
            "Rayagada and Gupteswar, coffee plantations at Pottangi, the Kolab reservoir and "
            "weekly haats where Bonda, Paraja and Gadaba traders meet. The Jagannath temple at "
            "Koraput, the Gupteswar cave shrine and the Duduma falls are the anchors; the "
            "Deomali peak, Odisha's highest, is a further climb.\n\n"
            "At 486 km it is a long drive from Bhubaneswar — plan two nights minimum, or take "
            "the train one way and let a WayTero cab handle the hill sections. Tour packages on "
            "this route already include the haat days, so the itinerary and the driving are "
            "planned together."
        ),
        "best_time": "October to March; haat days vary by village",
        "ideal_duration": "3 days",
        "seo_title": "Koraput Cabs & Tribal Odisha Tours from Bhubaneswar",
        "seo_description": (
            "Koraput cab from Bhubaneswar — 487 km through the Eastern Ghats. Outstation fares "
            "and tribal-belt tour packages covering Jeypore, Gupteswar and Rayagada."
        ),
        "seo_keywords": "koraput cab, bhubaneswar to koraput taxi, tribal odisha tour, jeypore gupteswar package",
        "cover_package_slug": "tribal-odisha-koraput-rayagada",
        "package_slugs": ["tribal-odisha-koraput-rayagada"],
        "route_slugs": ["bhubaneswar-to-koraput"],
        "highlights": [
            {
                "title": "Gupteswar cave temple",
                "text": "A limestone cave shrine to Shiva on the Kolab, south of Jeypore.",
            },
            {
                "title": "Weekly haats",
                "text": "Tribal markets around Koraput and Rayagada, each on a different weekday.",
            },
            {
                "title": "Deomali peak",
                "text": "Odisha's highest point, a forested climb above the ghats.",
            },
        ],
    },
    {
        "slug": "udayagiri-ratnagiri-lalitgiri",
        "name": "Udayagiri–Ratnagiri–Lalitgiri",
        "kind": "HERITAGE",
        "city_id": 3,
        "district": "Jajpur",
        "local_area": "Udayagiri–Ratnagiri–Lalitgiri, Jajpur",
        "latitude": 20.6333,
        "longitude": 86.2667,
        "distance_km": 100.0,
        "drive_minutes": 150,
        "tagline": "Odisha's Buddhist diamond triangle — monasteries, stupas and Dhauli",
        "summary": "Three hilltop Buddhist sites in Jajpur district, with stupas, monastery ruins and a museum of stone Buddhas — a day trip with Dhauli.",
        "description": (
            "Udayagiri, Ratnagiri and Lalitgiri form Odisha's 'Diamond Triangle' of Buddhist "
            "sites in Jajpur district — a hilltop mahavihara with a massive stupa, monastery "
            "ruins, and a museum of stone Buddhas and votive tablets. Dhauli, where Ashoka's "
            "Kalinga war edict is carved beside a modern peace pagoda, sits on the same road out "
            "of Bhubaneswar.\n\n"
            "The circuit is about 100 km and two and a half hours from the city, spread over "
            "three low hills. A cab with a waiting allowance is the practical way to cover all "
            "three plus Dhauli in a day; the sites are quiet on weekdays and the light is best "
            "before noon."
        ),
        "best_time": "October to March; mornings for the excavations",
        "ideal_duration": "Full day",
        "seo_title": "Udayagiri Buddhist Circuit Cabs from Bhubaneswar",
        "seo_description": (
            "Cab to Udayagiri, Ratnagiri and Lalitgiri from Bhubaneswar — 100 km Buddhist "
            "circuit with Dhauli. Fixed outstation fares and a full-day waiting allowance."
        ),
        "seo_keywords": "udayagiri ratnagiri lalitgiri cab, buddhist circuit odisha, dhauli cab, bhubaneswar buddhist tour",
        "cover_package_slug": "buddhist-circuit-udayagiri-ratnagiri-lalitgiri",
        "package_slugs": ["buddhist-circuit-udayagiri-ratnagiri-lalitgiri"],
        "route_slugs": [],
        "highlights": [
            {
                "title": "Udayagiri mahavihara",
                "text": "A hilltop monastery and stupa complex with the region's largest excavation.",
            },
            {
                "title": "Ratnagiri",
                "text": "Monastery ruins and a museum of carved Buddhas and votive stupas.",
            },
            {
                "title": "Dhauli",
                "text": "Ashoka's rock edict and the Shanti Stupa on the Daya river.",
            },
        ],
    },
    {
        "slug": "gopalpur-on-sea",
        "name": "Gopalpur-on-Sea",
        "kind": "BEACH",
        "city_id": 1,
        "district": "Ganjam",
        "local_area": "Gopalpur-on-Sea",
        "latitude": 19.2667,
        "longitude": 84.9167,
        "distance_km": 173.7,
        "drive_minutes": 240,
        "tagline": "A quiet colonial-era beach town at the mouth of the Rushikulya",
        "summary": "A curving sand bay, a ruined shipping jetty and the Rushikulya turtle beach — Ganjam's low-key coastal escape, four hours from Bhubaneswar.",
        "description": (
            "Gopalpur-on-Sea is a small colonial-era port town in Ganjam district, now a "
            "low-key beach destination: a curving sand bay, the ruined shipping jetty, the "
            "Rushikulya river mouth where olive ridley turtles nest in winter, and lighthouse "
            "views over the Bay of Bengal. Taptapani's hot sulphur springs and the Chilika "
            "lagoon are within a day's drive.\n\n"
            "It is about 174 km and four hours from Bhubaneswar on NH-16. Most visitors combine "
            "Gopalpur with Taptapani and Chilika in a two- or three-day coastal loop; an "
            "outstation cab keeps the beach stops flexible and the drive comfortable."
        ),
        "best_time": "November to February; turtle nesting at Rushikulya in winter",
        "ideal_duration": "2 days, or a 3-day coastal loop",
        "seo_title": "Gopalpur Beach Cabs & Tours from Bhubaneswar",
        "seo_description": (
            "Gopalpur-on-Sea cab from Bhubaneswar — 174 km, about 4 hours. Outstation fares, "
            "waiting allowance and Gopalpur–Taptapani–Chilika tour packages."
        ),
        "seo_keywords": "gopalpur cab, bhubaneswar to gopalpur taxi, gopalpur beach tour, taptapani package",
        "cover_package_slug": "gopalpur-beach-taptapani-hot-springs",
        "package_slugs": ["gopalpur-beach-taptapani-hot-springs"],
        "route_slugs": ["bhubaneswar-to-gopalpur"],
        "highlights": [
            {
                "title": "Gopalpur beach",
                "text": "A wide, quiet bay with the old jetty and a lighthouse at the point.",
            },
            {
                "title": "Rushikulya rookery",
                "text": "The river-mouth beach where olive ridley turtles nest between December and March.",
            },
            {
                "title": "Taptapani springs",
                "text": "Hot sulphur springs inland, a common add-on on the return leg.",
            },
        ],
    },
    {
        "slug": "sambalpur-hirakud",
        "name": "Sambalpur & Hirakud",
        "kind": "HERITAGE",
        "city_id": 2,
        "district": "Sambalpur",
        "local_area": "Hirakud, Sambalpur",
        "latitude": 21.4669,
        "longitude": 83.9812,
        "distance_km": 284.9,
        "drive_minutes": 360,
        "tagline": "The world's longest earthen dam, textiles and western Odisha's hills",
        "summary": "Hirakud's 26 km dam across the Mahanadi, the Samaleswari temple and Bargarh's handlooms — western Odisha's weekend circuit.",
        "description": (
            "Sambalpur is western Odisha's cultural capital, set where the Mahanadi meets the "
            "Hirakud reservoir. The Hirakud Dam — the world's longest earthen dam — stretches "
            "26 km across the river, with the Gandhi Minar and Nehru Minar viewpoints; the "
            "Samaleswari temple, the handloom workshops at Bargarh and the Ushakothi wildlife "
            "sanctuary fill the rest of a weekend.\n\n"
            "The drive is 285 km, about six hours from Bhubaneswar, and the last stretch on "
            "NH-53 is fast. An outstation cab with a driver is the easiest way to cover the dam, "
            "temple and textile stops in two days without hiring locally."
        ),
        "best_time": "October to February",
        "ideal_duration": "2 days",
        "seo_title": "Sambalpur & Hirakud Cabs from Bhubaneswar",
        "seo_description": (
            "Sambalpur cab from Bhubaneswar — 285 km to Hirakud Dam. Outstation fares, waiting "
            "allowance and Sambalpur–Hirakud–Bargarh tour packages."
        ),
        "seo_keywords": "sambalpur cab, hirakud dam tour, bhubaneswar to sambalpur taxi, bargarh handloom",
        "cover_package_slug": "sambalpur-hirakud-dam-tour",
        "package_slugs": ["sambalpur-hirakud-dam-tour"],
        "route_slugs": ["bhubaneswar-to-sambalpur"],
        "highlights": [
            {
                "title": "Hirakud Dam",
                "text": "The 26 km earthen dam and its Gandhi Minar and Nehru Minar viewpoints.",
            },
            {
                "title": "Samaleswari Temple",
                "text": "Sambalpur's presiding shrine, at the centre of the old town.",
            },
            {
                "title": "Bargarh handlooms",
                "text": "IKAT and bandha weaving workshops, an hour west of Sambalpur.",
            },
        ],
    },
]


def upgrade() -> None:
    conn = op.get_bind()

    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS destinations (
                id                          BIGSERIAL PRIMARY KEY,
                uuid                        UUID NOT NULL DEFAULT gen_random_uuid() UNIQUE,
                slug                        VARCHAR(140) NOT NULL UNIQUE,
                name                        VARCHAR(200) NOT NULL,
                kind                        VARCHAR(30)  NOT NULL DEFAULT 'HERITAGE',
                city_id                     BIGINT NOT NULL REFERENCES cities(id) ON DELETE RESTRICT,
                state_id                    BIGINT REFERENCES states(id) ON DELETE SET NULL,
                district                    VARCHAR(120),
                local_area                  VARCHAR(160),
                latitude                    NUMERIC(10, 7),
                longitude                   NUMERIC(10, 7),
                distance_from_bhubaneswar_km NUMERIC(12, 2),
                distance_source             VARCHAR(10) NOT NULL DEFAULT 'MANUAL',
                drive_time_minutes          INTEGER,
                tagline                     VARCHAR(200),
                summary                     VARCHAR(500),
                description                 TEXT,
                best_time                   VARCHAR(200),
                ideal_duration              VARCHAR(100),
                cover_image_url             TEXT,
                cover_image_alt             VARCHAR(200),
                hero_video_url              TEXT,
                gallery                     JSONB NOT NULL DEFAULT '[]'::jsonb,
                highlights                  JSONB NOT NULL DEFAULT '[]'::jsonb,
                faqs                        JSONB NOT NULL DEFAULT '[]'::jsonb,
                seo_title                   VARCHAR(120),
                seo_description             VARCHAR(320),
                seo_keywords                VARCHAR(500),
                is_featured                 BOOLEAN NOT NULL DEFAULT FALSE,
                is_published                BOOLEAN NOT NULL DEFAULT FALSE,
                display_order               INTEGER NOT NULL DEFAULT 0,
                created_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
                CONSTRAINT chk_destinations_kind CHECK (
                    kind IN ('TEMPLE','BEACH','LAKE','WILDLIFE','HILL','HERITAGE',
                             'ISLAND','WATERFALL','ADVENTURE','CITY')
                ),
                CONSTRAINT chk_destinations_distance CHECK (
                    distance_from_bhubaneswar_km IS NULL
                    OR distance_from_bhubaneswar_km >= 0
                ),
                CONSTRAINT chk_destinations_distance_source CHECK (
                    distance_source IN ('GOOGLE','HAVERSINE','MANUAL')
                )
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_destinations_published "
            "ON destinations (is_published, display_order)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_destinations_city ON destinations (city_id)"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_destinations_district ON destinations (district)"
        )
    )

    conn.execute(
        sa.text(
            """
            CREATE TABLE IF NOT EXISTS destination_tour_packages (
                id             BIGSERIAL PRIMARY KEY,
                destination_id BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
                package_id     BIGINT NOT NULL REFERENCES tour_packages(id) ON DELETE CASCADE,
                display_order  INTEGER NOT NULL DEFAULT 0,
                created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                CONSTRAINT uq_destination_tour UNIQUE (destination_id, package_id)
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_destination_tour_package "
            "ON destination_tour_packages (package_id)"
        )
    )

    conn.execute(
        sa.text(
            "ALTER TABLE cab_routes ADD COLUMN IF NOT EXISTS destination_id BIGINT "
            "REFERENCES destinations(id) ON DELETE SET NULL"
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS idx_cab_routes_destination "
            "ON cab_routes (destination_id)"
        )
    )

    # ── Seeds ────────────────────────────────────────────────────────────────
    for item in DESTINATIONS:
        conn.execute(
            sa.text(
                """
                INSERT INTO destinations (
                    slug, name, kind, city_id, state_id, district, local_area,
                    latitude, longitude, distance_from_bhubaneswar_km,
                    distance_source, drive_time_minutes, tagline, summary,
                    description, best_time, ideal_duration,
                    cover_image_url, cover_image_alt,
                    highlights, seo_title, seo_description, seo_keywords,
                    is_featured, is_published, display_order, gallery, faqs
                )
                SELECT
                    :slug, :name, :kind, :city_id, 1, :district, :local_area,
                    :latitude, :longitude, :distance_km,
                    'MANUAL', :drive_minutes, :tagline, :summary,
                    :description, :best_time, :ideal_duration,
                    cover.media_url, NULL,
                    CAST(:highlights AS JSONB), :seo_title, :seo_description,
                    :seo_keywords, FALSE, TRUE, 0, '[]'::jsonb, '[]'::jsonb
                FROM (SELECT 1) AS one
                LEFT JOIN LATERAL (
                    SELECT m.media_url
                      FROM tour_package_media m
                      JOIN tour_packages p ON p.id = m.package_id
                     WHERE p.slug = :cover_package
                       AND m.media_url IS NOT NULL
                     ORDER BY (m.is_primary IS NOT TRUE), m.display_order
                     LIMIT 1
                ) cover ON TRUE
                ON CONFLICT (slug) DO NOTHING
                """
            ),
            {
                **item,
                "cover_package": item["cover_package_slug"],
                "highlights": __import__("json").dumps(item["highlights"]),
            },
        )

    # Tour links (by slug, so a re-run is idempotent).
    for item in DESTINATIONS:
        for index, package_slug in enumerate(item["package_slugs"]):
            conn.execute(
                sa.text(
                    """
                    INSERT INTO destination_tour_packages
                        (destination_id, package_id, display_order)
                    SELECT d.id, p.id, :ord
                      FROM destinations d, tour_packages p
                     WHERE d.slug = :destination
                       AND p.slug = :package
                    ON CONFLICT (destination_id, package_id) DO NOTHING
                    """
                ),
                {
                    "destination": item["slug"],
                    "package": package_slug,
                    "ord": index,
                },
            )

    # Cab-route links: the corridor each destination already sells.
    for item in DESTINATIONS:
        for route_slug in item["route_slugs"]:
            conn.execute(
                sa.text(
                    """
                    UPDATE cab_routes r
                       SET destination_id = d.id
                      FROM destinations d
                     WHERE d.slug = :destination
                       AND r.slug = :route
                       AND r.destination_id IS NULL
                    """
                ),
                {"destination": item["slug"], "route": route_slug},
            )

    # Cover alt text from the row's own columns — never empty, never a bind
    # parameter reused with two inferred types (asyncpg rejects that).
    conn.execute(
        sa.text(
            """
            UPDATE destinations
               SET cover_image_alt = name || ' — ' || tagline
             WHERE cover_image_alt IS NULL AND tagline IS NOT NULL
            """
        )
    )

    # Gallery from the linked packages' media; alt text is never empty.
    conn.execute(
        sa.text(
            """
            UPDATE destinations d
               SET gallery = COALESCE((
                    SELECT jsonb_agg(
                               jsonb_build_object(
                                   'image_url', m.media_url,
                                   'alt_text', d.name || ' — ' || d.tagline,
                                   'caption', COALESCE(m.caption, d.name)
                               ) ORDER BY (m.is_primary IS NOT TRUE), m.display_order
                           )
                      FROM destination_tour_packages dtp
                      JOIN tour_package_media m ON m.package_id = dtp.package_id
                     WHERE dtp.destination_id = d.id
                       AND m.media_url IS NOT NULL
                       AND m.media_url IS DISTINCT FROM d.cover_image_url
               ), '[]'::jsonb)
            """
        )
    )

    # Two honest FAQs per destination, generated from the stored distance.
    conn.execute(
        sa.text(
            """
            UPDATE destinations
               SET faqs = jsonb_build_array(
                    jsonb_build_object(
                        'question', 'How far is ' || name || ' from Bhubaneswar?',
                        'answer',
                            'About ' || trim(to_char(distance_from_bhubaneswar_km, 'FM9999999.0'))
                            || ' km, roughly '
                            || (drive_time_minutes / 60) || ' hr '
                            || lpad((drive_time_minutes % 60)::text, 2, '0')
                            || ' min by road. WayTero quotes the fare from this distance — '
                            || 'the price you see is the outstation package, not a meter estimate.'
                    ),
                    jsonb_build_object(
                        'question', 'Can I book a cab from Bhubaneswar to ' || name || '?',
                        'answer',
                            'Yes. Choose one-way or round trip with a waiting allowance, pick a '
                            || 'sedan, SUV or MUV, and the fare is calculated from the '
                            || 'Bhubaneswar rate card. Self-drive cars are also available in '
                            || 'Bhubaneswar if you would rather drive yourself.'
                    )
               )
             WHERE distance_from_bhubaneswar_km IS NOT NULL
               AND drive_time_minutes IS NOT NULL
            """
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("ALTER TABLE cab_routes DROP COLUMN IF EXISTS destination_id"))
    conn.execute(sa.text("DROP TABLE IF EXISTS destination_tour_packages"))
    conn.execute(sa.text("DROP TABLE IF EXISTS destinations"))
