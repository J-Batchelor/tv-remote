#!/usr/bin/env python3
"""Pull public-domain art from two museums' open collections (the Met and the
Cleveland Museum of Art) and format it for the Samsung Frame (3840x2160 JPEG).

No Art Store subscription involved: these are public-domain works the
museums publish for unrestricted use. The bridge uses this module for the
"Public art" section; it also runs standalone to pre-download a pack:

    python3 artfetch.py            # download + format the curated set
    python3 artfetch.py --list     # show the catalog
"""
from __future__ import annotations

import io
import json
import os
import re
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("TV_REMOTE_DATA", ROOT / "data")) / "public-art"
# Your own art: every zip or folder of pictures in here becomes a collection.
MY_ART = CACHE.parent / "my-art"
MET = "https://collectionapi.metmuseum.org/public/collection/v1"
FRAME_W, FRAME_H = 3840, 2160

# Curated public-domain works. Entries with a "query" are found by searching
# the Met (title + artist scored); the others name a museum and object ID, and
# are looked up there. Either way there are no hardcoded image URLs to rot.
CURATED = [
    {"slug": "great-wave", "season": "all", "title": "The Great Wave off Kanagawa",
     "artist": "Katsushika Hokusai", "query": "Under the Wave off Kanagawa Hokusai"},
    {"slug": "manet-boating", "season": "summer", "title": "Boating",
     "artist": "Edouard Manet", "query": "Boating Manet"},
    {"slug": "circus-sideshow", "season": "all", "title": "Circus Sideshow",
     "artist": "Georges Seurat", "query": "Circus Sideshow Seurat"},
    {"slug": "boulevard-montmartre", "season": "winter",
     "title": "The Boulevard Montmartre on a Winter Morning",
     "artist": "Camille Pissarro",
     "query": "Boulevard Montmartre Winter Morning Pissarro"},
    {"slug": "wheat-field-cypresses", "season": "summer", "title": "Wheat Field with Cypresses",
     "artist": "Vincent van Gogh", "query": "Wheat Field with Cypresses van Gogh"},
    {"slug": "van-gogh-self-portrait", "season": "all", "title": "Self-Portrait with a Straw Hat",
     "artist": "Vincent van Gogh",
     "query": "Self-Portrait with a Straw Hat van Gogh"},
    {"slug": "madame-x", "season": "all", "title": "Madame X",
     "artist": "John Singer Sargent", "query": "Madame X Sargent",
     "bars": True},
    {"slug": "washington-delaware", "season": "winter", "title": "Washington Crossing the Delaware",
     "artist": "Emanuel Leutze", "query": "Washington Crossing the Delaware Leutze"},
    {"slug": "vermeer-pitcher", "season": "all", "title": "Young Woman with a Water Pitcher",
     "artist": "Johannes Vermeer", "query": "Young Woman with a Water Pitcher Vermeer"},
    {"slug": "rembrandt-aristotle", "season": "all", "title": "Aristotle with a Bust of Homer",
     "artist": "Rembrandt van Rijn", "query": "Aristotle with a Bust of Homer Rembrandt"},
    {"slug": "heart-of-andes", "season": "summer", "title": "The Heart of the Andes",
     "artist": "Frederic Edwin Church", "query": "The Heart of the Andes Church"},
    {"slug": "rocky-mountains", "season": "all", "title": "The Rocky Mountains, Lander's Peak",
     "artist": "Albert Bierstadt", "query": "Rocky Mountains Lander's Peak Bierstadt"},
    {"slug": "oxbow", "season": "autumn", "title": "The Oxbow",
     "artist": "Thomas Cole", "query": "The Oxbow Thomas Cole"},
    {"slug": "plum-garden", "season": "spring", "title": "Plum Garden at Kamata",
     "artist": "Utagawa Hiroshige", "query": "Plum Garden Kamata Hiroshige"},
    {"slug": "degas-dance", "season": "all", "title": "The Dance Class",
     "artist": "Edgar Degas", "query": "The Dance Class Degas"},
    {"slug": "cezanne-apples", "season": "autumn", "title": "Still Life with Apples and a Pot of Primroses",
     "artist": "Paul Cézanne", "query": "Still Life with Apples Primroses Cezanne"},
    # Seasonal additions (all verified public-domain at the Met)
    {"slug": "sisley-winter", "season": "winter",
     "title": "Rue Eugène Moussoir at Moret: Winter",
     "artist": "Alfred Sisley", "query": "Rue Eugene Moussoir Moret Winter Sisley"},
    {"slug": "avercamp-winter", "season": "winter",
     "title": "Winter Landscape with a Hunter and his Dog",
     "artist": "Hendrick Avercamp",
     "query": "Winter Landscape Hunter Dog Avercamp"},
    {"slug": "hiroshige-snow-sumida", "season": "winter",
     "title": "Snow on the Sumida River",
     "artist": "Utagawa Hiroshige", "query": "Snow on the Sumida River Hiroshige"},
    {"slug": "daubigny-apple-blossoms", "season": "spring",
     "title": "Apple Blossoms",
     "artist": "Charles-François Daubigny", "query": "Apple Blossoms Daubigny"},
    {"slug": "inness-spring-blossoms", "season": "spring",
     "title": "Spring Blossoms, Montclair, New Jersey",
     "artist": "George Inness", "query": "Spring Blossoms Montclair Inness"},
    {"slug": "hiroshige-cherry-arashiyama", "season": "spring",
     "title": "Cherry Blossoms at Arashiyama",
     "artist": "Utagawa Hiroshige",
     "query": "Cherry Blossoms Arashiyama Hiroshige"},
    {"slug": "church-aegean", "season": "summer",
     "title": "The Aegean Sea",
     "artist": "Frederic Edwin Church", "query": "The Aegean Sea Church"},
    {"slug": "bruegel-harvesters", "season": "autumn",
     "title": "The Harvesters",
     "artist": "Pieter Bruegel the Elder", "query": "The Harvesters Bruegel"},
    {"slug": "millet-haystacks", "season": "autumn",
     "title": "Haystacks: Autumn",
     "artist": "Jean-François Millet", "query": "Haystacks Autumn Millet"},
    {"slug": "cropsey-pompton", "season": "autumn",
     "title": "Pompton Plains, New Jersey",
     "artist": "Jasper Francis Cropsey",
     "query": "Pompton Plains New Jersey Cropsey"},
    {"slug": "pissarro-harvest", "season": "autumn",
     "title": "The Harvest, Pontoise",
     "artist": "Camille Pissarro", "query": "The Harvest Pontoise Pissarro"},
    # Museum and object ID checked: public domain, sharp enough for 4K
    {"slug": "monet-red-kerchief", "season": "winter",
     "title": "The Red Kerchief",
     "artist": "Claude Monet", "museum": "cma", "id": 135382},
    {"slug": "neer-frozen-river", "season": "winter",
     "title": "Sports on a Frozen River",
     "artist": "Aert van der Neer", "museum": "met", "id": 437192},
    {"slug": "pissarro-tuileries-winter", "season": "winter",
     "title": "The Garden of the Tuileries on a Winter Afternoon",
     "artist": "Camille Pissarro", "museum": "met", "id": 437314},
    {"slug": "hiroshige-evening-snow", "season": "winter",
     "title": "Evening Snow at Kambara",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 152495, "fit": "matte"},
    {"slug": "hiroshige-snow-bridge", "season": "winter",
     "title": "Meguro Drum Bridge and Sunset Hill",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 106968},
    {"slug": "monet-antibes", "season": "spring",
     "title": "Gardener's House at Antibes",
     "artist": "Claude Monet", "museum": "cma", "id": 95272},
    {"slug": "van-gogh-irises", "season": "spring",
     "title": "Irises",
     "artist": "Vincent van Gogh", "museum": "met", "id": 436528},
    {"slug": "van-gogh-roses", "season": "spring",
     "title": "Roses",
     "artist": "Vincent van Gogh", "museum": "met", "id": 436534},
    {"slug": "cole-schroon", "season": "autumn",
     "title": "View of Schroon Mountain, After a Storm",
     "artist": "Thomas Cole", "museum": "cma", "id": 93014},
    {"slug": "church-twilight", "season": "autumn",
     "title": "Twilight in the Wilderness",
     "artist": "Frederic Edwin Church", "museum": "cma", "id": 141639},
    {"slug": "van-gogh-plane-trees", "season": "autumn",
     "title": "The Large Plane Trees",
     "artist": "Vincent van Gogh", "museum": "cma", "id": 125249},
    {"slug": "monet-pourville", "season": "all",
     "title": "Low Tide at Pourville",
     "artist": "Claude Monet", "museum": "cma", "id": 125234},
    {"slug": "pissarro-rouen", "season": "all",
     "title": "Morning, An Overcast Day, Rouen",
     "artist": "Camille Pissarro", "museum": "met", "id": 437308},
    {"slug": "van-gogh-cypresses", "season": "all",
     "title": "Cypresses",
     "artist": "Vincent van Gogh", "museum": "met", "id": 437980},
    {"slug": "van-gogh-poplars", "season": "all",
     "title": "Two Poplars in the Alpilles near Saint-Rémy",
     "artist": "Vincent van Gogh", "museum": "cma", "id": 135310},
    {"slug": "cezanne-victoire", "season": "all",
     "title": "Mount Sainte-Victoire",
     "artist": "Paul Cézanne", "museum": "cma", "id": 135185},
    {"slug": "cezanne-pigeon-tower", "season": "all",
     "title": "The Pigeon Tower at Bellevue",
     "artist": "Paul Cézanne", "museum": "cma", "id": 115405},
    {"slug": "hokusai-red-fuji", "season": "all",
     "title": "South Wind, Clear Sky (Red Fuji)",
     "artist": "Katsushika Hokusai", "museum": "met", "id": 36490, "fit": "matte"},
    {"slug": "bierstadt-starr-king", "season": "all",
     "title": "Mount Starr King, Yosemite",
     "artist": "Albert Bierstadt", "museum": "cma", "id": 172815},
    {"slug": "bierstadt-merced", "season": "all",
     "title": "Merced River, Yosemite Valley",
     "artist": "Albert Bierstadt", "museum": "met", "id": 10150},
    {"slug": "kensett-lake-george", "season": "all",
     "title": "Lake George",
     "artist": "John Frederick Kensett", "museum": "met", "id": 11311},
    {"slug": "homer-northeaster", "season": "all",
     "title": "Northeaster",
     "artist": "Winslow Homer", "museum": "met", "id": 11130},
    {"slug": "turner-parliament", "season": "all",
     "title": "The Burning of the Houses of Lords and Commons",
     "artist": "J. M. W. Turner", "museum": "cma", "id": 122351},
    {"slug": "canaletto-san-marco", "season": "all",
     "title": "Piazza San Marco",
     "artist": "Canaletto", "museum": "met", "id": 435839},
    {"slug": "greco-toledo", "season": "all",
     "title": "View of Toledo",
     "artist": "El Greco", "museum": "met", "id": 436575},
    {"slug": "ruisdael-wheat-fields", "season": "all",
     "title": "Wheat Fields",
     "artist": "Jacob van Ruisdael", "museum": "met", "id": 437549},
    {"slug": "neer-sunset", "season": "all",
     "title": "Landscape at Sunset",
     "artist": "Aert van der Neer", "museum": "met", "id": 437191},
    {"slug": "redon-bouquet", "season": "all",
     "title": "Bouquet of Flowers",
     "artist": "Odilon Redon", "museum": "met", "id": 437379},
    {"slug": "redon-vase", "season": "all",
     "title": "Vase of Flowers",
     "artist": "Odilon Redon", "museum": "cma", "id": 135469},
    {"slug": "bosschaert-flowers", "season": "all",
     "title": "Flowers in a Glass",
     "artist": "Ambrosius Bosschaert", "museum": "cma", "id": 136207},
    {"slug": "inness-winter-sky", "season": "winter",
     "title": "A Winter Sky",
     "artist": "George Inness", "museum": "cma", "id": 109239},
    {"slug": "charreton-murol", "season": "winter",
     "title": "Murol in the Snow",
     "artist": "Victor Charreton", "museum": "cma", "id": 104197},
    {"slug": "kroll-park-winter", "season": "winter",
     "title": "The Park, Winter",
     "artist": "Leon Kroll", "museum": "cma", "id": 93015},
    {"slug": "kent-maine-coast", "season": "winter",
     "title": "Maine Coast",
     "artist": "Rockwell Kent", "museum": "cma", "id": 92936},
    {"slug": "bonheur-boars", "season": "winter",
     "title": "Wild Boars in the Snow",
     "artist": "Rosa Bonheur", "museum": "cma", "id": 150015},
    {"slug": "hiroshige-gion-snow", "season": "winter",
     "title": "Snow at the Gion Shrine",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 106961, "fit": "matte"},
    {"slug": "hiroshige-uchikawa-snow", "season": "winter",
     "title": "Evening Snow at Uchikawa",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 120226, "fit": "matte"},
    {"slug": "pissarro-tuileries-spring", "season": "spring",
     "title": "The Garden of the Tuileries on a Spring Morning",
     "artist": "Camille Pissarro", "museum": "met", "id": 437313},
    {"slug": "van-gogh-oleanders", "season": "spring",
     "title": "Oleanders",
     "artist": "Vincent van Gogh", "museum": "met", "id": 436530},
    {"slug": "cross-pink-cloud", "season": "spring",
     "title": "The Pink Cloud",
     "artist": "Henri-Edmond Cross", "museum": "cma", "id": 84371},
    {"slug": "van-gogh-first-steps", "season": "spring",
     "title": "First Steps, after Millet",
     "artist": "Vincent van Gogh", "museum": "met", "id": 436526},
    {"slug": "monet-agapanthus", "season": "summer",
     "title": "Water Lilies (Agapanthus)",
     "artist": "Claude Monet", "museum": "cma", "id": 136510},
    {"slug": "chase-seaside", "season": "summer",
     "title": "At the Seaside",
     "artist": "William Merritt Chase", "museum": "met", "id": 10464},
    {"slug": "caillebotte-trouville", "season": "summer",
     "title": "Villas at Trouville",
     "artist": "Gustave Caillebotte", "museum": "cma", "id": 91231},
    {"slug": "sisley-villeneuve", "season": "summer",
     "title": "The Bridge at Villeneuve-la-Garenne",
     "artist": "Alfred Sisley", "museum": "met", "id": 437680},
    {"slug": "renoir-naples", "season": "summer",
     "title": "The Bay of Naples",
     "artist": "Auguste Renoir", "museum": "met", "id": 437427},
    {"slug": "van-gogh-sunflowers", "season": "summer",
     "title": "Sunflowers",
     "artist": "Vincent van Gogh", "museum": "met", "id": 436524},
    {"slug": "homer-snap-whip", "season": "summer",
     "title": "Snap the Whip",
     "artist": "Winslow Homer", "museum": "met", "id": 11140},
    {"slug": "kensett-october", "season": "autumn",
     "title": "An October Day in the White Mountains",
     "artist": "John Frederick Kensett", "museum": "cma", "id": 143477},
    {"slug": "cropsey-mount-washington", "season": "autumn",
     "title": "Mount Washington, New Hampshire",
     "artist": "Jasper Francis Cropsey", "museum": "cma", "id": 143771},
    {"slug": "inness-sunny-autumn", "season": "autumn",
     "title": "Sunny Autumn Day",
     "artist": "George Inness", "museum": "cma", "id": 134072},
    {"slug": "gifford-wood-path", "season": "autumn",
     "title": "Autumn, a Wood Path",
     "artist": "Sanford Robinson Gifford", "museum": "cma", "id": 172806},
    {"slug": "sisley-marly", "season": "autumn",
     "title": "View of Marly-le-Roi from Coeur-Volant",
     "artist": "Alfred Sisley", "museum": "met", "id": 437682},
    {"slug": "renoir-chrysanthemums", "season": "autumn",
     "title": "Bouquet of Chrysanthemums",
     "artist": "Auguste Renoir", "museum": "met", "id": 438012},
    {"slug": "pissarro-lock", "season": "all",
     "title": "The Lock at Pontoise",
     "artist": "Camille Pissarro", "museum": "cma", "id": 155626},
    {"slug": "pissarro-fishmarket", "season": "all",
     "title": "Fishmarket",
     "artist": "Camille Pissarro", "museum": "cma", "id": 74228},
    {"slug": "sisley-saint-mammes", "season": "all",
     "title": "Saint-Mammès, Loing Canal",
     "artist": "Alfred Sisley", "museum": "cma", "id": 136760},
    {"slug": "renoir-seashore", "season": "all",
     "title": "By the Seashore",
     "artist": "Auguste Renoir", "museum": "met", "id": 437430},
    {"slug": "renoir-roses", "season": "all",
     "title": "Roses in a Vase",
     "artist": "Pierre-Auguste Renoir", "museum": "cma", "id": 120286},
    {"slug": "degas-barre", "season": "all",
     "title": "Dancers Practicing at the Barre",
     "artist": "Edgar Degas", "museum": "met", "id": 436139},
    {"slug": "manet-berck", "season": "all",
     "title": "Boats at Berck-sur-Mer",
     "artist": "Édouard Manet", "museum": "cma", "id": 119697},
    {"slug": "boudin-bordeaux", "season": "all",
     "title": "View of Bordeaux, from the Quai des Chartrons",
     "artist": "Eugène Boudin", "museum": "cma", "id": 153388},
    {"slug": "boudin-beach-scene", "season": "all",
     "title": "Beach Scene",
     "artist": "Eugène Boudin", "museum": "cma", "id": 98000},
    {"slug": "van-gogh-olive-trees", "season": "all",
     "title": "Olive Trees",
     "artist": "Vincent van Gogh", "museum": "met", "id": 437998},
    {"slug": "seurat-gray-weather", "season": "all",
     "title": "Gray Weather, Grande Jatte",
     "artist": "Georges Seurat", "museum": "met", "id": 438015},
    {"slug": "cezanne-viaduct", "season": "all",
     "title": "Mont Sainte-Victoire and the Viaduct",
     "artist": "Paul Cézanne", "museum": "met", "id": 435877},
    {"slug": "cezanne-ginger-jar", "season": "all",
     "title": "Still Life with a Ginger Jar and Eggplants",
     "artist": "Paul Cézanne", "museum": "met", "id": 435881},
    {"slug": "cezanne-card-players", "season": "all",
     "title": "The Card Players",
     "artist": "Paul Cézanne", "museum": "met", "id": 435868},
    {"slug": "gauguin-siesta", "season": "all",
     "title": "The Siesta",
     "artist": "Paul Gauguin", "museum": "met", "id": 436449},
    {"slug": "hokusai-rain-fuji", "season": "all",
     "title": "Rain Below the Mountain",
     "artist": "Katsushika Hokusai", "museum": "cma", "id": 118800, "fit": "matte"},
    {"slug": "hiroshige-shono", "season": "all",
     "title": "Driving Rain at Shōno",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 126086, "fit": "matte"},
    {"slug": "hiroshige-takanawa", "season": "all",
     "title": "Full Moon over Takanawa",
     "artist": "Utagawa Hiroshige", "museum": "cma", "id": 111652, "fit": "matte"},
    {"slug": "church-san-pedro", "season": "all",
     "title": "The Monastery of San Pedro",
     "artist": "Frederic Edwin Church", "museum": "cma", "id": 173180},
    {"slug": "gifford-wilderness", "season": "all",
     "title": "A Home in the Wilderness",
     "artist": "Sanford Robinson Gifford", "museum": "cma", "id": 144968},
    {"slug": "gifford-tivoli", "season": "all",
     "title": "Tivoli",
     "artist": "Sanford Robinson Gifford", "museum": "met", "id": 10947},
    {"slug": "inness-delaware", "season": "all",
     "title": "Delaware Water Gap",
     "artist": "George Inness", "museum": "met", "id": 11229},
    {"slug": "courbet-alps", "season": "all",
     "title": "Panoramic View of the Alps",
     "artist": "Gustave Courbet", "museum": "cma", "id": 141168},
    {"slug": "bierstadt-storm", "season": "all",
     "title": "Fir Trees and Storm Clouds",
     "artist": "Albert Bierstadt", "museum": "cma", "id": 150968},
    {"slug": "homer-maine-coast", "season": "all",
     "title": "Maine Coast",
     "artist": "Winslow Homer", "museum": "met", "id": 11126},
    {"slug": "homer-moonlight", "season": "all",
     "title": "Moonlight, Wood Island Light",
     "artist": "Winslow Homer", "museum": "met", "id": 11127},
    {"slug": "homer-early-morning", "season": "all",
     "title": "Early Morning After a Storm at Sea",
     "artist": "Winslow Homer", "museum": "cma", "id": 106088},
    {"slug": "turner-whalers", "season": "all",
     "title": "Whalers",
     "artist": "J. M. W. Turner", "museum": "met", "id": 437854},
    {"slug": "courbet-etretat", "season": "all",
     "title": "The Cliff at Étretat",
     "artist": "Gustave Courbet", "museum": "cma", "id": 110953},
    {"slug": "heade-point-judith", "season": "all",
     "title": "Point Judith, Rhode Island",
     "artist": "Martin Johnson Heade", "museum": "cma", "id": 144967},
    {"slug": "guardi-san-marco", "season": "all",
     "title": "Piazza San Marco",
     "artist": "Francesco Guardi", "museum": "met", "id": 436597},
    {"slug": "goyen-emmerich", "season": "all",
     "title": "View of Emmerich",
     "artist": "Jan van Goyen", "museum": "cma", "id": 135840},
    {"slug": "constable-salisbury", "season": "all",
     "title": "Salisbury Cathedral from the Bishop's Grounds",
     "artist": "John Constable", "museum": "met", "id": 435922},
    {"slug": "fantin-summer-flowers", "season": "all",
     "title": "Summer Flowers",
     "artist": "Henri Fantin-Latour", "museum": "met", "id": 438031},
    {"slug": "fantin-asters", "season": "all",
     "title": "Asters and Fruit on a Table",
     "artist": "Henri Fantin-Latour", "museum": "met", "id": 437997},
    {"slug": "fantin-roses", "season": "all",
     "title": "Roses in a Vase",
     "artist": "Henri Fantin-Latour", "museum": "cma", "id": 149562},
    # Christmas and New Year; shown by "Follow the seasons" in December
    {"slug": "holiday-robin-cart", "season": "all",
     "title": "Christmas",
     "artist": "Anonymous (1874 card)", "museum": "met", "id": 768558},
    {"slug": "holiday-santa-visit", "season": "all",
     "title": "Christmas, United States",
     "artist": "W. Duke, Sons & Co.", "museum": "met", "id": 424610},
    {"slug": "holiday-mistletoe", "season": "all",
     "title": "Christmas, England",
     "artist": "W. Duke, Sons & Co.", "museum": "met", "id": 424558},
    {"slug": "holiday-merry-england", "season": "all",
     "title": "Christmas in Merry England",
     "artist": "W. Duke, Sons & Co.", "museum": "met", "id": 424559},
    {"slug": "holiday-prang-holly", "season": "all",
     "title": "Holly",
     "artist": "Louis Prang & Co.", "museum": "met", "id": 412757},
    {"slug": "holiday-st-nicholas", "season": "all",
     "title": "St. Nicholas, Christmas Number",
     "artist": "Anonymous (1896 poster)", "museum": "met", "id": 680839},
    {"slug": "holiday-harpers-star", "season": "all",
     "title": "Harper's Magazine, Christmas",
     "artist": "Harvey Ellis", "museum": "met", "id": 339102},
    {"slug": "holiday-frohe-weihnachten", "season": "all",
     "title": "Merry Christmas! (Frohe Weihnachten!)",
     "artist": "Moriz Jung", "museum": "met", "id": 389199},
    {"slug": "holiday-skating-pond", "season": "all",
     "title": "Central Park, Winter: The Skating Pond",
     "artist": "Currier & Ives", "museum": "cma", "id": 141995},
    {"slug": "holiday-snowball", "season": "all",
     "title": "Three Boys Making a Snowman",
     "artist": "Suzuki Harunobu", "museum": "met", "id": 55145},
    {"slug": "holiday-palais-de-glace", "season": "all",
     "title": "Ice Skating Rink",
     "artist": "Jules Chéret", "museum": "cma", "id": 149254},
    {"slug": "holiday-christmas-tree", "season": "all",
     "title": "The Christmas Tree",
     "artist": "Winslow Homer", "museum": "cma", "id": 121356},
    {"slug": "holiday-christmas-belles", "season": "all",
     "title": "Christmas Belles",
     "artist": "Winslow Homer", "museum": "met", "id": 392199},
    {"slug": "holiday-magi", "season": "all",
     "title": "The Adoration of the Magi",
     "artist": "Giovanni di Paolo", "museum": "cma", "id": 122223},
    {"slug": "holiday-nativity", "season": "all",
     "title": "The Nativity",
     "artist": "Gerard David", "museum": "cma", "id": 135311},
    # Wide paintings that fill the screen
    {"slug": "morisot-reading", "season": "spring",
     "title": "Reading",
     "artist": "Berthe Morisot", "museum": "cma", "id": 128072},
    {"slug": "guillaumin-frost", "season": "winter",
     "title": "Valley of the Sédelle: White Frost",
     "artist": "Armand Guillaumin", "museum": "cma", "id": 140331},
    {"slug": "seurat-bathers-study", "season": "all",
     "title": "Study for \"Bathers at Asnières\"",
     "artist": "Georges Seurat", "museum": "cma", "id": 135512},
    {"slug": "mcfee-fruits-flowers", "season": "all",
     "title": "Fruits and Flowers",
     "artist": "Henry Lee McFee", "museum": "cma", "id": 109628},
    {"slug": "bellotto-san-marco", "season": "all",
     "title": "Piazza San Marco, Venice",
     "artist": "Bernardo Bellotto", "museum": "cma", "id": 137224},
    {"slug": "vuillard-cafe-wepler", "season": "all",
     "title": "Café Wepler",
     "artist": "Édouard Vuillard", "museum": "cma", "id": 128074},
    {"slug": "lane-boston-harbor", "season": "all",
     "title": "Harbor of Boston, with the City in the Distance",
     "artist": "Fitz Henry Lane", "museum": "cma", "id": 163456},
    {"slug": "cole-florence", "season": "all",
     "title": "View of Florence",
     "artist": "Thomas Cole", "museum": "cma", "id": 136911},
    {"slug": "eakins-biglin", "season": "summer",
     "title": "The Biglin Brothers Turning the Stake",
     "artist": "Thomas Eakins", "museum": "cma", "id": 151904},
    {"slug": "vedder-music-party", "season": "all",
     "title": "The Music Party",
     "artist": "Elihu Vedder", "museum": "cma", "id": 157434},
    {"slug": "johnson-winding-yarn", "season": "all",
     "title": "Winding Yarn (Interior of a Nantucket Kitchen)",
     "artist": "Eastman Johnson", "museum": "cma", "id": 173167},
    {"slug": "teniers-dancing", "season": "all",
     "title": "Landscape with Peasants Dancing",
     "artist": "David Teniers", "museum": "cma", "id": 159501},
    {"slug": "macewen-ghost-story", "season": "all",
     "title": "The Ghost Story",
     "artist": "Walter MacEwen", "museum": "cma", "id": 105224},
    {"slug": "vallotton-corn-fields", "season": "summer",
     "title": "Corn Fields",
     "artist": "Félix Vallotton", "museum": "cma", "id": 83462},
    {"slug": "duncanson-kashmir", "season": "all",
     "title": "Vale of Kashmir",
     "artist": "Robert S. Duncanson", "museum": "cma", "id": 171296},
    {"slug": "duncanson-lake-pepin", "season": "all",
     "title": "View of Lake Pepin, Minnesota",
     "artist": "Robert S. Duncanson", "museum": "cma", "id": 125236},
    {"slug": "whittredge-haywain", "season": "autumn",
     "title": "Landscape with Haywain",
     "artist": "Worthington Whittredge", "museum": "cma", "id": 148215},
    {"slug": "hart-new-england", "season": "spring",
     "title": "Morning in New England",
     "artist": "James M. Hart", "museum": "cma", "id": 173657},
    {"slug": "gifford-haverstraw", "season": "all",
     "title": "Haverstraw Bay",
     "artist": "Sanford Robinson Gifford", "museum": "cma", "id": 169614},
    {"slug": "haseltine-capri", "season": "all",
     "title": "Capri",
     "artist": "William Stanley Haseltine", "museum": "cma", "id": 148312},
    {"slug": "picknell-brittany", "season": "summer",
     "title": "Pointe de Cabellou, Brittany",
     "artist": "William L. Picknell", "museum": "cma", "id": 151796},
    {"slug": "rehn-october-day", "season": "autumn",
     "title": "An October Day",
     "artist": "Frank K. M. Rehn", "museum": "cma", "id": 106958},
    {"slug": "inness-wheat-field", "season": "autumn",
     "title": "The Wheat Field",
     "artist": "George Inness", "museum": "cma", "id": 149422},
    {"slug": "titian-magi", "season": "all",
     "title": "Adoration of the Magi",
     "artist": "Titian", "museum": "cma", "id": 134620},
    {"slug": "renoir-guernsey", "season": "summer",
     "title": "Hills around the Bay of Moulin Huet, Guernsey",
     "artist": "Auguste Renoir", "museum": "met", "id": 437431},
    {"slug": "boudin-trouville", "season": "all",
     "title": "On the Beach at Trouville",
     "artist": "Eugène Boudin", "museum": "met", "id": 435749},
    {"slug": "boudin-beaulieu", "season": "summer",
     "title": "Beaulieu: The Bay of Fourmis",
     "artist": "Eugène Boudin", "museum": "met", "id": 435750},
    {"slug": "boudin-village", "season": "spring",
     "title": "Village by a River",
     "artist": "Eugène Boudin", "museum": "met", "id": 435751},
    {"slug": "jongkind-honfleur", "season": "all",
     "title": "Honfleur",
     "artist": "Johan Barthold Jongkind", "museum": "met", "id": 436785},
    {"slug": "jongkind-pont-neuf", "season": "all",
     "title": "The Pont Neuf",
     "artist": "Johan Barthold Jongkind", "museum": "met", "id": 436787},
    {"slug": "cezanne-apples-study", "season": "autumn",
     "title": "Apples",
     "artist": "Paul Cézanne", "museum": "met", "id": 435866},
    {"slug": "ruoppolo-fruit-nuts", "season": "autumn",
     "title": "Still Life of Fruit and Nuts",
     "artist": "Giuseppe Ruoppolo", "museum": "met", "id": 816520},
    {"slug": "brueghel-flower-basket", "season": "spring",
     "title": "A Basket of Flowers",
     "artist": "Jan Brueghel the Younger", "museum": "met", "id": 435814},
    {"slug": "melendez-merienda", "season": "all",
     "title": "The Afternoon Meal (La Merienda)",
     "artist": "Luis Meléndez", "museum": "met", "id": 437053},
    {"slug": "dahl-copenhagen", "season": "winter",
     "title": "Copenhagen Harbor by Moonlight",
     "artist": "Johan Christian Dahl", "museum": "met", "id": 439343},
    {"slug": "degas-sulking", "season": "all",
     "title": "Sulking",
     "artist": "Edgar Degas", "museum": "met", "id": 436162},
    {"slug": "brett-kynance", "season": "all",
     "title": "Kynance",
     "artist": "John Brett", "museum": "met", "id": 435775},
    {"slug": "aivazovsky-moonlight", "season": "all",
     "title": "Ship by Moonlight",
     "artist": "Ivan Aivazovsky", "museum": "met", "id": 437979},
    {"slug": "berghe-winter-castle", "season": "winter",
     "title": "A Winter Landscape with Ice Skaters and an Imaginary Castle",
     "artist": "Christoffel van den Berghe", "museum": "met", "id": 438373},
    {"slug": "beerstraten-sloten", "season": "winter",
     "title": "Skating at Sloten, near Amsterdam",
     "artist": "Johannes Abrahamsz Beerstraten", "museum": "met", "id": 435633},
    # Van Gogh painted almost nothing wide. These are cropped to fill the screen,
    # "focus" saying how far down (0 top, 1 bottom); only used with FILLS.
    {"slug": "wheat-field-cypresses-wide", "season": "summer",
     "title": "Wheat Field with Cypresses", "artist": "Vincent van Gogh",
     "museum": "met", "id": 436535, "fit": "crop", "focus": 0.38},
    {"slug": "van-gogh-first-steps-wide", "season": "spring",
     "title": "First Steps, after Millet", "artist": "Vincent van Gogh",
     "museum": "met", "id": 436526, "fit": "crop", "focus": 0.6},
    {"slug": "van-gogh-irises-wide", "season": "spring",
     "title": "Irises", "artist": "Vincent van Gogh",
     "museum": "met", "id": 436528, "fit": "crop", "focus": 0.25},
    {"slug": "van-gogh-oleanders-wide", "season": "summer",
     "title": "Oleanders", "artist": "Vincent van Gogh",
     "museum": "met", "id": 436530, "fit": "crop", "focus": 0.15},
    {"slug": "van-gogh-olive-trees-wide", "season": "all",
     "title": "Olive Trees", "artist": "Vincent van Gogh",
     "museum": "met", "id": 437998, "fit": "crop", "focus": 0.5},
    {"slug": "van-gogh-olive-pickers-wide", "season": "autumn",
     "title": "Women Picking Olives", "artist": "Vincent van Gogh",
     "museum": "met", "id": 436536, "fit": "crop", "focus": 0.55},
    {"slug": "van-gogh-plane-trees-wide", "season": "autumn",
     "title": "The Large Plane Trees", "artist": "Vincent van Gogh",
     "museum": "cma", "id": 125249, "fit": "crop", "focus": 0.5},
]

# What you can browse and rotate besides the seasons: key -> (name, slugs).
COLLECTIONS = {
    "holidays": ("Christmas & holidays", """
        holiday-robin-cart holiday-santa-visit
        holiday-mistletoe holiday-merry-england
        holiday-prang-holly holiday-st-nicholas
        holiday-harpers-star holiday-frohe-weihnachten
        holiday-skating-pond holiday-snowball
        holiday-palais-de-glace
        holiday-christmas-tree holiday-christmas-belles
        holiday-magi holiday-nativity
        kroll-park-winter
        titian-magi berghe-winter-castle
        beerstraten-sloten""".split()),
    "impressionists": ("Impressionists", """
        monet-agapanthus monet-antibes monet-pourville
        monet-red-kerchief renoir-naples renoir-seashore renoir-roses
        caillebotte-trouville pissarro-lock pissarro-fishmarket
        pissarro-harvest pissarro-tuileries-spring sisley-villeneuve
        sisley-marly sisley-saint-mammes sisley-winter manet-boating
        manet-berck boudin-beach-scene degas-dance degas-barre chase-seaside
        morisot-reading guillaumin-frost
        renoir-guernsey boudin-trouville
        boudin-beaulieu boudin-village
        degas-sulking""".split()),
    "van-gogh-cezanne": ("Van Gogh, Cézanne & Seurat", """
        wheat-field-cypresses-wide van-gogh-first-steps-wide
        van-gogh-irises-wide van-gogh-oleanders-wide
        van-gogh-olive-trees-wide van-gogh-olive-pickers-wide
        van-gogh-plane-trees-wide
        wheat-field-cypresses van-gogh-cypresses van-gogh-irises
        van-gogh-roses van-gogh-oleanders van-gogh-sunflowers
        van-gogh-olive-trees van-gogh-first-steps van-gogh-plane-trees
        van-gogh-poplars van-gogh-self-portrait cezanne-victoire
        cezanne-viaduct cezanne-pigeon-tower cezanne-card-players
        cezanne-ginger-jar cezanne-apples seurat-gray-weather
        circus-sideshow cross-pink-cloud gauguin-siesta
        seurat-bathers-study cezanne-apples-study""".split()),
    "japan": ("Japanese prints", """
        great-wave hokusai-red-fuji hokusai-rain-fuji plum-garden
        hiroshige-cherry-arashiyama hiroshige-shono hiroshige-takanawa
        hiroshige-evening-snow hiroshige-gion-snow
        hiroshige-uchikawa-snow hiroshige-snow-bridge
        hiroshige-snow-sumida""".split()),
    "landscapes": ("Grand landscapes", """
        heart-of-andes church-twilight church-san-pedro
        rocky-mountains bierstadt-starr-king bierstadt-merced
        bierstadt-storm oxbow cole-schroon kensett-lake-george
        kensett-october cropsey-pompton cropsey-mount-washington
        gifford-wilderness gifford-tivoli inness-delaware courbet-alps
        cole-florence vallotton-corn-fields
        duncanson-kashmir duncanson-lake-pepin
        whittredge-haywain hart-new-england
        gifford-haverstraw inness-wheat-field""".split()),
    "sea": ("Sea & coast", """
        homer-northeaster homer-maine-coast homer-moonlight
        homer-early-morning church-aegean turner-whalers
        heade-point-judith courbet-etretat manet-berck monet-pourville
        boudin-beach-scene boudin-bordeaux caillebotte-trouville
        renoir-naples chase-seaside kent-maine-coast great-wave
        lane-boston-harbor gifford-haverstraw
        haseltine-capri picknell-brittany
        rehn-october-day boudin-trouville
        boudin-beaulieu jongkind-honfleur
        dahl-copenhagen brett-kynance
        aivazovsky-moonlight""".split()),
    "flowers": ("Flowers & still life", """
        van-gogh-irises-wide van-gogh-oleanders-wide
        van-gogh-irises van-gogh-roses van-gogh-oleanders
        van-gogh-sunflowers renoir-roses renoir-chrysanthemums
        fantin-summer-flowers fantin-asters fantin-roses redon-bouquet
        redon-vase bosschaert-flowers cezanne-apples
        cezanne-ginger-jar
        mcfee-fruits-flowers cezanne-apples-study
        ruoppolo-fruit-nuts brueghel-flower-basket
        melendez-merienda""".split()),
    "city": ("City life", """
        boulevard-montmartre pissarro-rouen pissarro-fishmarket
        pissarro-tuileries-winter pissarro-tuileries-spring
        kroll-park-winter boudin-bordeaux canaletto-san-marco
        guardi-san-marco turner-parliament
        bellotto-san-marco vuillard-cafe-wepler
        lane-boston-harbor cole-florence
        jongkind-pont-neuf dahl-copenhagen""".split()),
    "masters": ("Old Masters", """
        vermeer-pitcher rembrandt-aristotle bruegel-harvesters
        greco-toledo canaletto-san-marco guardi-san-marco
        ruisdael-wheat-fields goyen-emmerich constable-salisbury
        neer-sunset neer-frozen-river avercamp-winter
        bosschaert-flowers
        bellotto-san-marco teniers-dancing
        titian-magi ruoppolo-fruit-nuts
        brueghel-flower-basket melendez-merienda
        berghe-winter-castle beerstraten-sloten""".split()),
    "people": ("Portraits & people", """
        vermeer-pitcher madame-x van-gogh-self-portrait
        rembrandt-aristotle renoir-seashore cezanne-card-players
        gauguin-siesta degas-dance degas-barre manet-boating
        homer-snap-whip washington-delaware monet-red-kerchief
        morisot-reading seurat-bathers-study
        vuillard-cafe-wepler eakins-biglin
        vedder-music-party johnson-winding-yarn
        teniers-dancing macewen-ghost-story
        degas-sulking""".split()),
}
# Works wide enough to fill the screen (what format_for_frame crops rather than
# mats), measured once so nothing has to be downloaded to know.
FILLS = set("""
    wheat-field-cypresses-wide van-gogh-first-steps-wide
    van-gogh-irises-wide van-gogh-oleanders-wide
    van-gogh-olive-trees-wide van-gogh-olive-pickers-wide
    van-gogh-plane-trees-wide
    great-wave circus-sideshow washington-delaware heart-of-andes
    rocky-mountains oxbow avercamp-winter daubigny-apple-blossoms
    inness-spring-blossoms hiroshige-cherry-arashiyama church-aegean
    bruegel-harvesters cropsey-pompton neer-frozen-river monet-antibes
    cole-schroon church-twilight monet-pourville bierstadt-starr-king
    bierstadt-merced kensett-lake-george homer-northeaster
    canaletto-san-marco neer-sunset inness-winter-sky kroll-park-winter
    bonheur-boars monet-agapanthus chase-seaside van-gogh-sunflowers
    homer-snap-whip kensett-october cropsey-mount-washington sisley-marly
    pissarro-lock renoir-roses manet-berck boudin-bordeaux
    boudin-beach-scene church-san-pedro gifford-wilderness gifford-tivoli
    inness-delaware courbet-alps bierstadt-storm homer-maine-coast
    homer-early-morning heade-point-judith goyen-emmerich
    holiday-robin-cart holiday-christmas-tree holiday-christmas-belles
    morisot-reading guillaumin-frost seurat-bathers-study
    mcfee-fruits-flowers bellotto-san-marco vuillard-cafe-wepler
    lane-boston-harbor cole-florence eakins-biglin vedder-music-party
    johnson-winding-yarn teniers-dancing macewen-ghost-story
    vallotton-corn-fields duncanson-kashmir duncanson-lake-pepin
    whittredge-haywain hart-new-england gifford-haverstraw haseltine-capri
    picknell-brittany rehn-october-day inness-wheat-field titian-magi
    renoir-guernsey boudin-trouville boudin-beaulieu boudin-village
    jongkind-honfleur jongkind-pont-neuf cezanne-apples-study
    ruoppolo-fruit-nuts brueghel-flower-basket melendez-merienda
    dahl-copenhagen degas-sulking brett-kynance aivazovsky-moonlight
    berghe-winter-castle beerstraten-sloten
""".split())
SEASONS = ("winter", "spring", "summer", "autumn")


def _pretty(name: str) -> str:
    """'0003-snowfall-in-the-valley.jpg' -> 'Snowfall in the valley'"""
    name = re.sub(r"[-_\s]+", " ", re.sub(r"^\d+[-_ ]+", "", name)).strip()
    return name[:1].upper() + name[1:] if name else "Untitled"


_packs: dict = {"seen": None, "packs": {}}


def packs() -> dict:
    """The collections in MY_ART: key -> (name, entries). Zips are read in
    place, without unpacking. Looked at again only when something changed."""
    if not MY_ART.is_dir():
        return {}
    files, seen = {}, []
    for top in sorted(MY_ART.iterdir()):
        if top.name.startswith((".", "__")):
            continue
        # "Landscapes-Part-1-of-3" and its siblings are one collection
        label = re.sub(r"[-_ ]*part[-_ ]*\d+[-_ ]*of[-_ ]*\d+", "",
                       top.name if top.is_dir() else top.stem, flags=re.I)
        if top.is_dir():
            for folder, _, names in os.walk(top):
                seen.append((folder, os.stat(folder).st_mtime_ns))
                files.setdefault(label, []).extend(
                    (os.path.join(folder, n), None) for n in names)
        elif top.suffix.lower() == ".zip":
            stat = top.stat()
            seen.append((str(top), stat.st_mtime_ns, stat.st_size))
            files.setdefault(label, []).append((str(top), "zip"))
        else:
            seen.append((str(top), 0))
            files.setdefault("My art", []).append((str(top), None))
    if seen == _packs["seen"]:
        return _packs["packs"]
    found = {}
    for name, sources in files.items():
        pictures = []
        for path, kind in sources:
            if kind == "zip":
                try:
                    with zipfile.ZipFile(path) as z:
                        pictures += [(path, n) for n in z.namelist()]
                except (OSError, zipfile.BadZipFile):
                    print(f"my-art: {path} isn't a complete zip (yet)",
                          flush=True)
            else:
                pictures.append((path, None))
        key = "my-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                       or f"{zlib.crc32(name.encode()):08x}")
        entries = []
        for path, member in sorted(pictures, key=lambda p: (p[1] or p[0])):
            inner = member or os.path.relpath(path, MY_ART)
            file = Path(inner)
            if file.suffix.lower() not in (".jpg", ".jpeg", ".png") or \
                    any(p.startswith((".", "__")) for p in file.parts):
                continue
            entries.append({
                "slug": f"{key}-{zlib.crc32(inner.encode()):08x}",
                "season": None, "title": _pretty(file.stem),
                "artist": _pretty(name), "file": (path, member)})
        if entries:
            found[key] = (_pretty(name), entries)
    _packs.update(seen=seen, packs=found)
    return found


def _read_own(entry: dict) -> bytes:
    path, member = entry["file"]
    if member is None:
        return Path(path).read_bytes()
    with zipfile.ZipFile(path) as z:
        return z.read(member)


def set_name(key: str) -> str:
    if key in packs():
        return packs()[key][0]
    return COLLECTIONS[key][0] if key in COLLECTIONS else key.title()


def pieces_for(key: str, fill_only: bool = False) -> list:
    """The works in a season or collection; optionally only those that fill
    the screen instead of sitting on a mat."""
    if key.startswith("my-"):
        return packs().get(key, ("", []))[1]
    if key in COLLECTIONS:
        found = [entry_for(slug) for slug in COLLECTIONS[key][1]]
    else:
        found = [e for e in CURATED if e["season"] == key]
    return [e for e in found if (e["slug"] in FILLS if fill_only
                                 else "focus" not in e)]



def _get(url: str, timeout: int) -> bytes:
    import time
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "tv-remote/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # museums drop connections on big originals
            last = e
            time.sleep(2 * (attempt + 1))
    raise last


def _get_json(url: str) -> dict:
    return json.loads(_get(url, 30))


def _get_bytes(url: str) -> bytes:
    return _get(url, 90)


def _lookup(museum: str, object_id: int) -> dict:
    """Image addresses of one museum object, if it is (still) free to use."""
    if museum == "cma":
        obj = _get_json("https://openaccess-api.clevelandart.org/api/"
                        f"artworks/{object_id}")["data"]
        images = obj.get("images") or {}
        free = obj.get("share_license_status") == "CC0" and "print" in images
        image = images.get("print", {}).get("url")
        thumb = images.get("web", {}).get("url") or image
        source = obj.get("url")
    else:
        obj = _get_json(f"{MET}/objects/{object_id}")
        image = obj.get("primaryImage")
        free = obj.get("isPublicDomain") and image
        thumb = obj.get("primaryImageSmall") or image
        source = obj.get("objectURL")
    if not free:
        raise RuntimeError("The museum no longer offers this image freely")
    return {"met_title": obj.get("title"), "image": image, "thumb": thumb,
            "source": source}


def resolve(entry: dict) -> dict:
    """Find the museum object for a curated entry; cached on disk."""
    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE / f"{entry['slug']}.json"
    if cache_file.exists():
        return json.loads(cache_file.read_text())
    if "museum" in entry:
        found = _lookup(entry["museum"], entry["id"])
        resolved = {"slug": entry["slug"], "title": entry["title"],
                    "artist": entry["artist"], **found}
        cache_file.write_text(json.dumps(resolved, indent=2))
        return resolved
    q = urllib.parse.quote(entry["query"])
    found = _get_json(f"{MET}.1/search?q={q}&hasImages=true&limit=10")
    best, best_score = None, -1
    title_words = {w.lower() for w in entry["title"].split() if len(w) > 3}
    artist_last = entry["artist"].split()[-1].lower()
    for oid in (found.get("objectIDs") or [])[:10]:
        try:
            obj = _get_json(f"{MET}/objects/{oid}")
        except Exception:
            continue  # stale IDs in search results 404; skip them
        if not obj.get("isPublicDomain") or not obj.get("primaryImage"):
            continue
        artist_match = artist_last in \
            (obj.get("artistDisplayName") or "").lower()
        title_hits = sum(1 for w in title_words
                         if w in (obj.get("title") or "").lower())
        if not artist_match or title_hits == 0:
            continue  # never substitute a different artist's work
        score = 3 + title_hits
        if score > best_score:
            best, best_score = obj, score
    if not best:
        raise RuntimeError(f"No public-domain Met image found for "
                           f"{entry['title']}")
    resolved = {"slug": entry["slug"], "title": entry["title"],
                "artist": entry["artist"],
                "met_title": best.get("title"),
                "image": best["primaryImage"],
                "thumb": best.get("primaryImageSmall") or best["primaryImage"],
                "source": best.get("objectURL")}
    cache_file.write_text(json.dumps(resolved, indent=2))
    return resolved


def _trim_edges(img, limit: int = 30):
    """Cut the thin black edge many museum photos have. At most 6% a side
    (30 of 500 lines; more for a photo known to have wide black bars);
    if it is still black there, it's the painting itself and stays."""
    small = img.convert("L").resize((500, 500))
    w, h = small.size

    def black(box):  # how much of this line is black, 0 to 1
        hist = small.crop(box).histogram()
        return sum(hist[:40]) / sum(hist)

    def depth(line):
        n = 0
        while n < limit and black(line(n)) >= 0.75:
            n += 1
        if n in (0, limit):
            return 0
        # In a slightly tilted photo the edge tapers off: follow it to its
        # end. If it doesn't end soon, that's a dark painting.
        for m in range(n, n + 11):
            if black(line(m)) < 0.15:
                return m + 1
        return n + 2
    left = depth(lambda n: (n, 0, n + 1, h))
    top = depth(lambda n: (0, n, w, n + 1))
    right = depth(lambda n: (w - 1 - n, 0, w - n, h))
    bottom = depth(lambda n: (0, h - 1 - n, w, h - n))
    return img.crop((round(left * img.width / w), round(top * img.height / h),
                     img.width - round(right * img.width / w),
                     img.height - round(bottom * img.height / h)))


# Raise this when the formatting changes: pictures are then made again, and
# replaced on the Frame.
FORMAT_VERSION = 3


def _mat_colour(img) -> tuple:
    """A muted, fairly dark tone from the painting. A white mat glares: on a
    TV it is a lit surface, not paper."""
    import colorsys
    r, g, b = img.resize((1, 1), 4).getpixel((0, 0))  # 4 = area average
    hue, _, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    return tuple(round(c * 255) for c in
                 colorsys.hls_to_rgb(hue, 0.27, min(sat, 0.5) * 0.45))


def format_for_frame(data: bytes, mode: str = "auto",
                     bars: bool = False, focus: float | None = None) -> bytes:
    """3840x2160 JPEG. mode: crop (full-bleed center crop), matte (whole
    painting on a mat in a tone that suits it), auto (crop landscape, matte the rest)."""
    from PIL import Image
    img = _trim_edges(Image.open(io.BytesIO(data)).convert("RGB"), 125 if bars else 30)
    w, h = img.size
    if mode == "auto":
        mode = "crop" if w / h >= 1.35 else "matte"
    if mode == "crop":
        scale = max(FRAME_W / w, FRAME_H / h)
        if focus is not None:
            scale *= 1.03  # loses the worn edges of the canvas
        img = img.resize((round(w * scale), round(h * scale)),
                         Image.LANCZOS)
        x = (img.width - FRAME_W) // 2
        y = round((img.height - FRAME_H) * (0.5 if focus is None else focus))
        img = img.crop((x, y, x + FRAME_W, y + FRAME_H))
    else:  # matte
        margin = 110
        scale = min((FRAME_W - 2 * margin) / w, (FRAME_H - 2 * margin) / h)
        img = img.resize((round(w * scale), round(h * scale)),
                         Image.LANCZOS)
        canvas = Image.new("RGB", (FRAME_W, FRAME_H), _mat_colour(img))
        canvas.paste(img, ((FRAME_W - img.width) // 2,
                           (FRAME_H - img.height) // 2))
        img = canvas
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def prepare_photo(data: bytes, ext: str) -> tuple[bytes, str]:
    """Turn a phone photo upright and shrink it to what the Frame can show,
    which makes the upload much smaller. Returned as is if it already fits."""
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(data))
    turned = img.getexif().get(0x0112, 1) != 1
    w, h = img.size
    if turned:
        img = ImageOps.exif_transpose(img)
        w, h = img.size
    # Big enough to fill the screen either way it gets cropped.
    scale = max(FRAME_W / w, FRAME_H / h)
    if scale >= 1 and not turned:
        return data, ext
    if scale < 1:
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=92,
                            icc_profile=img.info.get("icc_profile")
                            if img.mode == "RGB" else None)
    return out.getvalue(), "jpg"


def entry_for(slug: str) -> dict:
    for entry in CURATED:
        if entry["slug"] == slug:
            return entry
    if slug.startswith("my-"):
        for _, entries in packs().values():
            for entry in entries:
                if entry["slug"] == slug:
                    return entry
    raise RuntimeError(f"Unknown artwork '{slug}'")


def fetch_formatted(slug: str, mode: str = "auto") -> tuple[bytes, dict]:
    entry = entry_for(slug)
    if "file" in entry:
        from PIL import Image
        data = _read_own(entry)
        img = Image.open(io.BytesIO(data))
        if img.format != "JPEG" or img.size != (FRAME_W, FRAME_H):
            data = format_for_frame(data, mode)
        return data, entry
    CACHE.mkdir(parents=True, exist_ok=True)
    out_file = CACHE / f"{slug}-{mode}-v{FORMAT_VERSION}.jpg"
    resolved = resolve(entry)
    if out_file.exists():
        return out_file.read_bytes(), resolved
    # No fallback to the small web version: it is blurry at 4K, and would be
    # kept for good. A failed download is simply tried again later.
    formatted = format_for_frame(
        _get_bytes(resolved["image"]),
        entry.get("fit", mode) if mode == "auto" else mode,
                            bars=entry.get("bars", False), focus=entry.get("focus"))
    tmp = out_file.with_suffix(".tmp")  # never leave a half-written picture
    tmp.write_bytes(formatted)
    tmp.replace(out_file)
    for old in (f"{slug}-{mode}.jpg", *(f"{slug}-{mode}-v{v}.jpg"
                                        for v in range(2, FORMAT_VERSION))):
        (CACHE / old).unlink(missing_ok=True)
    return formatted, resolved


def thumbnail(slug: str) -> bytes:
    entry = entry_for(slug)  # first: rejects anything that isn't a known name
    CACHE.mkdir(parents=True, exist_ok=True)
    thumb_file = CACHE / f"{slug}-thumb.jpg"
    if thumb_file.exists():
        return thumb_file.read_bytes()
    if "file" in entry:
        from PIL import Image
        img = Image.open(io.BytesIO(_read_own(entry)))
        img.draft("RGB", (640, 360))  # decodes only what a preview needs
        img = img.convert("RGB")
        img.thumbnail((640, 640))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=82)
        data = out.getvalue()
    else:
        data = _get_bytes(resolve(entry)["thumb"])
    thumb_file.write_bytes(data)
    return data


if __name__ == "__main__":
    import sys
    if "--list" in sys.argv:
        for e in CURATED:
            print(f"{e['slug']:<24} {e['title']} — {e['artist']}")
        raise SystemExit
    mode = "auto"
    for arg in sys.argv[1:]:
        if arg in ("crop", "matte", "auto"):
            mode = arg
    for e in CURATED:
        try:
            data, resolved = fetch_formatted(e["slug"], mode)
            print(f"✓ {e['title']} ({len(data)//1024} KB) "
                  f"← {resolved['met_title']}")
        except Exception as exc:
            print(f"✗ {e['title']}: {exc}")
    print(f"\nFormatted art in {CACHE} — upload via the remote's Art panel, "
          "or copy to USB.")
