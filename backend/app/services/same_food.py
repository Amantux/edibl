"""Whether two names are the same food, so that having one covers a need for the other.

"Milk" is not "soya milk", and "Flour" is not "gluten-free flour". Two names are the same
only if every word that is in one of them and not in the other is KNOWN to change neither
what the food is nor who may eat it:

1. what the names claim ("vegan", "gluten free", "oat milk") has to agree, in both
   directions;
2. pack words, quality, preparation and brands are harmless anywhere;
3. a colour, cut, grade or origin is harmless only with the foods it is listed for ("red"
   with an onion, not with a sauce), and only if the other name says nothing of the kind:
   red onions are onions, but not white onions;
4. a word that names another food, or a claim, makes them two foods. The caller names the
   one that is there as a near match;
5. any other word is one nothing is known about, mostly a brand: UNSURE. A person is asked,
   and until then it does not count.

A gap in these lists costs a question. A word wrongly listed as harmless can harm somebody,
so when in doubt, leave it out. The words are read the way `food_claims` reads them (ADR-0006).
"""
import re
from functools import lru_cache

from . import food_claims
from .families import _STORE_BRANDS
from .food_claims import _says
from .food_reference import ReferenceUnavailable

_plain = lru_cache(maxsize=8192)(food_claims._plain)

#: The same food in the same words (whatever their order, or "soy" for "soya").
SAME_WORDS = 3
#: The same food, but one name says more: "Whole milk" and "milk".
SAME_FOOD = 2
#: Nothing known says it is another food, and nothing says it is the same.
UNSURE = 1
DIFFERENT = 0


def _set(text: str) -> frozenset:
    return frozenset(_plain(text).split())


# "Cheddar style" may be made of anything, and only a recipe says "to taste".
_HARMLESS = food_claims._HARMLESS - {"style", "taste"} | {"reggiano"}

# Preparation, wherever it is said. What a recipe asks for may say more: "butter, melted".
_PREPARED = _set("boneless skinless peeled pitted cored cubed halved quartered crushed "
                 "uncooked unpeeled stoned deseeded unwaxed lean seedless loose crumbled")
_ONLY_ASKED = _set("melted softened beaten mashed toasted rinsed drained sifted packed heaped "
                   "optional room temperature torn roughly lightly plus more serving "
                   "serve dusting greasing garnish needed taste")

# Sausages are of pork unless it says so. Who asks for pork ones does not get any sausage.
_ONLY_THERE = {"sausage": _set("pork")}

# Harmless elsewhere, but not here: fresh pasta is made with egg.
_NOT_HARMLESS = {"fresh": _set("pasta noodle lasagne"), "frozen": _set("yogurt"),
                 "tray": _set("milk"), "thin": _set("milk"),
                 "ready": _set("meal"), "special": _set("rice"),
                 "crushed": _set("pepper"), "ground": _set("red"), "green": _set("onion")}

_RED_MEAT = "beef pork lamb veal venison mutton"
_MEAT = _RED_MEAT + " chicken turkey duck"
_FISH = "salmon cod haddock tuna trout mackerel plaice"
_HERBS = ("basil oregano thyme rosemary sage parsley mint dill coriander cilantro tarragon "
          "marjoram bay chive")
_SPICES = ("cumin coriander cinnamon ginger turmeric paprika pepper nutmeg clove allspice "
           "cardamom")
_PLAIN_FOODS = _MEAT + " " + _FISH + (" bacon ham butter cheddar milk honey egg potato tomato "
                                      "apple strawberry asparagus carrot onion")

def _foods(text: str) -> tuple:
    """((the words of a food, its last word), ...); "olive_oil" is one food."""
    return tuple((frozenset(words), words[-1])
                 for words in (_plain(food).split() for food in text.split()))


#: Rule 3: {words: the foods they are harmless with}. The food has to be what the name is
#: about: chestnut mushrooms are mushrooms, and a mushroom and chestnut soup is a soup.
_WITH = {_set(words): _foods(foods) for words, foods in {
    "red white yellow green brown black orange purple golden":
        "onion pepper cabbage grape apple potato tomato rice sugar bread mushroom lentil olive "
        "kale chard carrot asparagus lettuce chilli quinoa courgette flour kidney_bean",
    "italian french spanish irish welsh english scottish british american danish dutch":
        _PLAIN_FOODS + " olive_oil",
    "cornish": "salt butter",
    "scottish": "oat",
    "aberdeen angus": "beef",
    "peruvian": "ginger",
    "alaskan norwegian atlantic pacific": _FISH,
    "english": "cucumber",
    "french": "brie camembert",
    "greek": "yogurt",
    # Milk and butter
    "whole semi skimmed skim full fat filtered homogenised homogenized": "milk",
    "full fat": "cheese",
    "salted unsalted slightly": "butter peanut cashew pistachio",
    # Cuts
    "breast thigh leg drumstick fillet filet": "chicken turkey duck",
    "sirloin ribeye rump": "steak",
    "loin chop steak rib shoulder belly rump sirloin ribeye fillet filet joint brisket":
        _RED_MEAT + " " + _FISH,
    "mince minced ground": _MEAT,
    "mince minced": "garlic ginger onion",
    "back streaky rasher smoked unsmoked": "bacon",
    "sprig weed": _HERBS,
    "leave leaf": _HERBS + " lettuce spinach",
    "stalk stick": "celery cinnamon butter lemongrass",
    "clove bulb": "garlic",
    "root": "ginger",
    "mini": "cucumber",
    "heart": "celery",
    "wedge": "parmesan",
    "blanched": "almond",
    "spring water": "tuna chickpea",
    "chunk": "tuna pineapple",
    "piece": "walnut pecan cashew almond",
    "flake flaked": "salt almond",
    "ball": "mozzarella",
    "cube": "chicken_stock beef_stock vegetable_stock",
    "head": "garlic broccoli lettuce cauliflower cabbage",
    "floret": "broccoli cauliflower",
    "baby": "spinach potato carrot corn sweetcorn courgette mushroom",
    "whole": _SPICES + " chicken turkey duck almond hazelnut",
    # Preparation
    "ground powdered": _SPICES + " almond coffee",
    "dried": _HERBS + " herb chilli pasta spaghetti yeast chickpea bean lentil",
    "roast roasted": "chicken peanut almond cashew hazelnut",
    "raw king cooked": "prawn",
    "canned": "tomato chickpea bean lentil tuna salmon sweetcorn corn pineapple peach "
              "coconut_milk pea sardine mackerel anchovy",
    "active dry instant fast action easy bake": "yeast",
    # Grades and varieties
    "virgin": "olive_oil",
    "caster granulated cane demerara": "sugar",
    "sea table flaky rock kosher": "salt",
    "plain": "flour yogurt",
    "set": "yogurt",
    "strong": "flour",
    "soft light dark": "sugar",
    "light dark": "soy_sauce",
    "unsweetened": "cocoa_powder",
    "sharp": "cheddar",
    "clear runny set raw manuka acacia": "honey",
    "crunchy smooth creamy": "peanut_butter",
    "firm silken": "tofu",
    "cooked wafer thin": "ham",
    "brown burford": "egg",                     # not "white": egg whites are not eggs
    "flat curly": "parsley",
    "curly cavolo nero": "kale",
    "garden petit": "pea",
    "rolled porridge old fashioned quick": "oat",
    "long grain basmati jasmine arborio risotto": "rice",
    "cherry plum vine salad beef heirloom": "tomato",
    "double concentrate concentrated": "tomato_puree tomato_paste",
    "tomato passata": "passata ketchup",
    "cold pressed": "olive_oil rapeseed_oil",
    "apple": "cider_vinegar",
    "elbow": "macaroni",
    "bell": "pepper",
    "button closed cup portobello chestnut": "mushroom",
    "maris piper russet baking king edward charlotte yukon gold desiree": "potato",
    "granny smith gala braeburn pink lady bramley fuji honeycrisp royal jazz": "apple",
    "navel easy peel": "orange",
    "conference": "pear",
    "medjool": "date",
    "chantenay rainbow": "carrot",
    "tenderstem": "broccoli",
    "young": "spinach",
    "ramiro mixed": "pepper",
    "split puy": "lentil",
    "yellowfin": "tuna",
    "iceberg romaine little gem": "lettuce",
    "savoy": "cabbage",
    "sweet": "paprika onion pepper",
    "cured": "ham bacon",
    "roma santini campari baby": "tomato",
    "sockeye skipjack albacore": _FISH,
    "raw tiger": "prawn shrimp",
    "calrose sushi thai easy cook": "rice",
    "cracked tellicherry": "pepper",
    "himalayan pink coarse iodized": "salt",
    "ceylon": "cinnamon",
    "hungarian": "paprika",
    "unrefined": "sugar",
    "squeezy wildflower": "honey",
    "slivered": "almond",
    "unbleached stoneground": "flour",
    "purple sprouting crown": "broccoli",
    "bella": "mushroom",
    "butterhead heart": "lettuce",
    "sweetheart": "cabbage",
    "persian": "cucumber",
    "garden": "mint",
    "italian": "parsley",
    "turkish": "bay",
    "beluga": "lentil",
    "idaho jersey royal rooster": "potato",
    "cox envy": "apple",
    "sicilian": "lemon",
    "wild": "blueberry salmon",
    "tenderloin slice": _RED_MEAT,
    "conchiglie": "pasta",
    # The kind of food, said after its own name.
    "cheese": "cheddar parmesan mozzarella feta brie stilton gouda edam halloumi ricotta "
              "camembert gruyere emmental mascarpone",
    "pasta": "spaghetti penne fusilli macaroni linguine",
    "spaghetti penne fusilli macaroni linguine": "pasta",
}.items()}

_KINDS = frozenset().union(*_WITH) - {last for foods in _WITH.values() for _, last in foods}
# Kinds that are foods as well: "Tomato and beef" is not beef tomatoes.
_FOOD_TOO = _set("beef chestnut cherry plum apple tomato cheese pasta spaghetti penne fusilli "
                 "macaroni linguine cup")
_JOINER = re.compile(r"\b(?:and|with|n|plus|in|or|of)\b|[&+,/:;()\[\]–—]| - ", re.IGNORECASE)
# These are a kind only in front of the food: "Tomato salad" is no salad tomato.
_IN_FRONT = _FOOD_TOO - _set("cheese pasta spaghetti penne fusilli macaroni linguine") \
    | _set("salad peel sushi risotto")

# Brands, and the foods that are the ordinary food when it is one of theirs: "Cadbury Eggs"
# are no eggs, and "Oxo Beef" is no beef. "" is a shop, which sells everything. One that is
# known for replacing foods (Alpro) or for a claim (Fairlife) belongs in _MAKERS.
_DAIRY = """milk butter cream yogurt cheddar parmesan mozzarella feta brie ricotta mascarpone
gouda halloumi cream_cheese creme_fraiche"""
_BAKING = "flour sugar cornflour yeast oat baking_powder baking_soda cocoa_powder syrup starch"
_SPICE = _SPICES + " " + _HERBS + " salt herb masala vanilla_extract chilli_powder"
_SPICE_RACK = _SPICE + " chickpea lentil bean vegetable_oil"
_TINS = """tomato bean chickpea lentil sweetcorn corn pea tuna salmon sardine mackerel passata
tomato_puree tomato_paste ketchup mayonnaise mustard olive_oil"""
_BRANDS = {_plain(b): _foods(foods) for brands, foods in {
    " | ".join(_STORE_BRANDS) + """ | tesco | sainsburys | sainsbury | asda | morrisons | waitrose
    | lidl | co op | ocado | marks & spencer | m&s | iceland""": "",
    """kerrygold | lurpak | country life | land o lakes | cravendale | arla | yeo valley | fage
    chobani | organic valley | cathedral city | pilgrims choice | tillamook | anchor | horizon
    galbani | president | cabot | cypressa | onken | danone | dannon | rachels | sargento
    belgioioso | grahams | cowbelle | plugra | dale farm | avonmore | darigold | maple hill
    clover farms | wyke farms | finlandia | davidstow | barbers | odysea | athenos | stonyfield
    oikos | dodoni | challenge | devondale | bega | mainland""": _DAIRY,
    """happy egg | clarence court | egglands best | vital farms | nellies | st ewe""": "egg",
    """hovis | warburtons | kingsmill | allinson | mcdougalls | homepride | king arthur | marriages
    gold medal | pillsbury | bobs red mill | silver spoon | tate & lyle | billingtons | domino
    swans down | argo | clabber girl | fleischmanns | davis | c&h | whitworths | dr oetker
    arm & hammer | doves farm | shipton mill | wessex mill | heckers | white lily | be ro
    brown & polson | rumford | white wings | csr | quaker | flahavans | jordans | mornflake
    natures own | sara lee | pepperidge farm""": _BAKING + " bread white_bread",
    """maldon | saxa | morton | diamond crystal | halen mon | cerebos | schwartz | mccormick | badia
    rajah | natco | trs | east end | heera | ktc | nielsen massey""": _SPICE_RACK,
    """heinz | hellmanns | branston | napolina | cirio | mutti | del monte | green giant | princes
    john west | hunts | goya | biona | eden | muir glen | contadina | cento | starkist | bumble bee
    chicken of the sea | merchant gourmet | clearspring | suma | leggos | ardmona | edgell | dukes
    best foods | colmans | sarsons | maille | grey poupon | edmond fallot""": _TINS
    + " soy_sauce vinegar",
    """barilla | de cecco | garofalo | rummo | gallo | ronzoni | buitoni | tilda | uncle bens
    bens original | veetee | akash | laila | mahatma | kohinoor | ainsley harriott | napolina""":
    "pasta spaghetti penne fusilli macaroni linguine lasagne rice couscous",
    """filippo berio | bertolli | colavita | carapelli | cobram estate | zoe | pompeian | mazola
    wesson | crisco | crisp n dry | lucy bee | pura | belazu | ponti | aspall | bragg""":
    "oil vinegar",
    "perdue | tyson | butterball | foster farms | moy park | bell & evans": "chicken turkey",
    "oscar mayer | hormel | smithfield | jimmy dean": "bacon ham pork",
    "rowse | capilano": "honey",
    "kikkoman | amoy | lee kum kee | blue dragon | squid brand": "soy_sauce coconut_milk fish_sauce",
    "skippy | jif | whole earth | manilife | meridian": "peanut_butter",
    "cadbury | bournville | hersheys | ghirardelli | lindt | nestle | green & blacks | montezumas":
    "dark_chocolate milk_chocolate white_chocolate cocoa_powder chocolate_chip",
    "knorr | oxo | kallo | maggi | swanson | progresso": """chicken_stock beef_stock
    vegetable_stock chicken_broth beef_broth""",
    "birds eye": "pea sweetcorn spinach broccoli",
    "muller": "yogurt", "ambrosia": "custard rice_pudding", "philadelphia": "cream_cheese",
    "youngs": "prawn", "pip & nut": "peanut_butter almond_butter", "campbells": "soup",
    "bovril": "beef_stock",
    "tropicana": "orange_juice apple_juice",
    "bonne maman | hartleys | tiptree | smuckers | welchs": "jam",
    "sun maid": "raisin", "planters": "peanut cashew", "blue diamond": "almond",
    "dole | chiquita | driscolls": "banana pineapple strawberry blueberry",
    "illy | lavazza": "coffee", "lea & perrins": "worcestershire_sauce",
    "franks redhot | tabasco | cholula | huy fong": "hot_sauce sriracha",
    "old el paso": "tortilla", "jus rol": "puff_pastry",
    "flora": "oil",                             # and a maker of vegan spreads: see _MAKERS
}.items() for b in re.split(r"[|\n]", brands) if b.strip()}
_BRAND = re.compile(r"\b(?:%s)\b" % "|".join(
    re.escape(b) for b in sorted(_BRANDS, key=len, reverse=True)))

# Makers known for food made without something: "Mozzarella" by Violife may well not be
# mozzarella. Their food is at most UNSURE, unless its name says what it is ("Oat Milk").
_MAKERS = [_plain(m) for line in """
alpro | oatly | violife | flora | quorn | fairlife | lactaid | schar | daiya | koko | vitalite
nush | beyond meat | beyond | impossible | gardein | vivera | miyokos | rude health | plenish
sproud | moma | rebel kitchen | ripple | wunda | naturli | earth balance | pure butter | follow your heart
applewood | sheese | greenvie | coconut collaborative | forager | meatless farm | this isnt
heura | lightlife | vegenaise | just egg | freee | genius | banza | explore cuisine | minor figures | cauldron
vitasoy | sojade | glebe farm | tofurky | squeaky bean | dandies | freedom mallows | udis | clives
lucky saint | eisberg | seedlip | athletic brewing | big drop | lyres | nozeco
canderel | truvia | losalt | lo salt
field roast | vegeset | vege set | simply delish | trex
""".strip().splitlines() for m in line.split("|")]
_MAKER = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(m) for m in _MAKERS))

# Foods with a common twin made without milk, meat, egg, wheat, alcohol, sugar, sodium or
# caffeine. An unlisted brand on one of them is a question: no list of makers is complete.
_REPLACED = _set("""milk butter cheese cream creme yogurt custard ghee cheddar parmesan mozzarella
feta brie ricotta halloumi mascarpone gouda mince beef pork chicken turkey bacon ham sausage burger
meatball nugget pepperoni salami chorizo lard suet gelatin gelatine jelly fish tuna salmon prawn shrimp egg mayonnaise honey flour bread roll wrap tortilla
pasta spaghetti penne fusilli macaroni linguine lasagne noodle couscous cracker biscuit cookie cake
pastry pizza chocolate oat pesto gravy stock soy
beer lager ale stout ipa cider wine prosecco cava champagne sangria gin rum vodka whisky whiskey
tequila spirit liqueur aperitif cocktail vermouth sugar sweetener salt coffee espresso""")

# Words of the reference foods' names that name no food, so a difference in them is a
# question and not an answer. (food_claims.food_words() has every word of those names.)
_DESCRIBES = food_claims._VAGUE | food_claims._SHAPES | _set("""
added additive all alaska alaskan america american andrea any archway arizona arrowhead asian
assorted atlantic australian average bagged baked baker baking barbecue bartlett base based
beaked bimbo bite blended boar boiled bone boneless boned bottled bottom boxed braised brand
brewed brick brined broiled bulk butt california canada canadian canned center centre central
chinese chopped chunk chunky classico clear club coarse coated coho cold colored commercial
common complete composite compressed concentrate concentrated condensed continental control
conventional cook cooked cooking cornish country covered cracked crimini crisp crispy crushed
cube cubed cultivated cup cured curly danish dark deep defatted dehydrated denver dice diluted
domestic dove drained dried dry dutch eastern easy edge edible energy england english enriched
european excluding expert expressed extender extra farm farmed fashioned fast fed filled filling
fillet firm flaked flaky flat fluid food fortified fortune four frame franc french fresh fresco
freshwater fried frosty frozen full fully gala garden generic gold golden gourd grade grand granny
granular granulated grated greek green greenland grill grilled hand hard harvest hash heart hearty
heat heated heavy heel heinz high home household hungarian husk imported including indian
individual industrial inside instant intermediate italian item japanese java juicy king kraft large
lean less light lightly like lima little long low lower made mary mashed may mechanically medium
mexican microwavable microwave microwaved mild mini miniature mission mix mixed mixture moderna
moist more moroccan most mountain multi multipurpose municipal muller natural naturally navajo
navel nectar new noir northern old only orchard oregon oriental oscar other outside over pacific
packaged packed parboiled part partially partly peel peeled people pepperidge performance pillsbury
piece pink plate point polish portion pre precooked prepackaged prepared preserved pressed prime
principal processed processing produced product program puff pulled pure quarter queen quick rack
ranch raw reconstituted reduced refined refrigerated reheated rehydrated remaining removed
restaurant retail rib ribeye rinsed ripe rising roast roasted roma root rose round royal ruby
russian sable scottish seedless select separated serve served serving shape shaped sharp shelf
short side silken silver similar simmered single skin skinless slice sliced slow small smoked smooth
snap soaked sockeye soft solid southern southwest spanish spear specified spiced spicy spot spotted
spray spread spring stabilized stalk standard state steamed stick stone store stored straight
strained strip style summer sun sunrise supreme sweet swiss table tablet tender tenderloin thai thick
thin thinly tiger tip toasted top topping total trail tropical turkish type typical ultra unbaked
unbleached uncooked under unheated unpeeled unprepared unroasted unsalted unspecified upside use used
using vacuum valencia valley variety very vienna vietnamese virginia vital warm washed water wedge
well welsh west whipped whipping whole wild wing winter without yellow york young zealand
""") - _set("sweet thai spread nectar roma barbecue rose cooking condensed cured")
# Said by hardly any reference food, and still no brand.
_DECIDES = food_claims._ALSO_FOODS | _set("""
halal kosher decaf decaff decaffeinated caffeine alcohol keto diabetic unsweetened pasteurised pasteurized unpasteurised
unpasteurized unhomogenised wholewheat wholemeal wholegrain multigrain malted brioche focaccia
powder substitute replacer replacement barista mylk goat sheep ewe buffalo ruby tamari pesto satay
""")

# One word for one thing.
_ALSO = {"minced": "mince", "skim": "skimmed", "filet": "fillet", "leave": "leaf",
         "peppercorn": "pepper", "parmigiano": "parmesan", "powdered": "ground", "chilly": "chili", "roast": "roasted"}


@lru_cache(maxsize=8192)
def said_by(name: str, brand: str = "", concept: str = "", family: str = "") -> food_claims.Asked:
    """What a product's names claim, and the words of its own name."""
    from .food_queue import asked_about
    return asked_about(name, brand, concept, family)


def _is(foods, words) -> bool:
    """Whether what these words are about is one of `foods`."""
    head = _head(words)
    return any(food <= set(words) and head == last for food, last in foods)


def _head(words) -> str:
    """The food itself, which English puts last. "Minced beef" and "beef mince" are beef."""
    said = [w for w in words if w not in _HARMLESS | _PREPARED]
    return ([w for w in said if w not in _KINDS] or said or [""])[-1]


@lru_cache(maxsize=8192)
def _unbranded(name: str, brand: str = "") -> tuple[str, bool]:
    """(the plain name without a brand in it, is its brand one known for this food?)"""
    plain = _plain(name)
    found = {m for text in (plain, _plain(brand)) for m in _BRAND.findall(text)}
    left = " ".join(_BRAND.sub(" ", plain).split())
    words = [_ALSO.get(w, w) for w in left.split()]
    known = all(not _BRANDS[b] or _is(_BRANDS[b], words) for b in found)
    return (left if left and known else plain), known


@lru_cache(maxsize=8192)
def _words(name: str, brand: str = "") -> frozenset:
    """The words of a name, without its brands and claims."""
    said = said_by(name, brand)
    named = _unbranded(name, brand)[0]
    if said.claims:                                     # "Oatly Oat Milk" says what it is
        named = " ".join(_MAKER.sub(" ", named).split()) or named
    words = {w for w in named.split() if w in said.words}
    words |= said.words - set(_plain(name).split())     # what the brand says: "Mince" by Quorn
    # ... and "Coffee" by "Kenco Decaf". (Eggs by "St Ewe" are no sheep's.)
    words |= set(_BRAND.sub(" ", _plain(brand)).split()) & _DECIDES
    # A drink made of a plant: "soy drink" is soy milk.
    if any(c.endswith(" milk") for c in said.claims):
        words = {"milk" if w == "drink" else w for w in words}
    return frozenset(_ALSO.get(w, w) for w in words)


def _joined(name: str) -> str:
    return _plain(name).replace(" ", "")


def same_name(one: str, other: str) -> bool:
    """The same words, whatever the script, the case and the spaces."""
    return bool(_joined(one)) and _joined(one) == _joined(other)


def _last(name: str, common) -> str:
    """What the name is about, of the words both have: the last one ("milk chocolate" is not
    "chocolate milk"), or the last before the first comma ("butter, vegan")."""
    kinds = _KINDS - {"white"} if "egg" in common else _KINDS   # egg whites are not eggs
    foods = common - _HARMLESS - kinds or common
    for part in (name.split(",")[0], name):
        words = [_ALSO.get(w, w) for w in _plain(part).split()]
        words = ["milk" if w == "drink" and w not in common else w for w in words]
        if found := [w for w in words if w in foods]:
            return found[-1]
    return ""


def _in_front(word: str, head: str, name: str) -> bool:
    """"Chestnut mushrooms, sliced", and not "Chestnut and mushroom" or "Mushroom chestnut"."""
    parts = [[_ALSO.get(w, w) for w in _plain(p).split()] for p in _JOINER.split(name)]
    return any(word in p and head in p[p.index(word):] for p in parts)


def _judge(words, common, head: str, name: str) -> int:
    """What it means that only one of two names has these words."""
    answer = SAME_FOOD
    joined = bool(_JOINER.search(name))
    for word in words:
        if _NOT_HARMLESS.get(word, frozenset()) & common:
            return DIFFERENT
        if word in _HARMLESS | _PREPARED or (
                (_in_front(word, head, name) if word in _IN_FRONT
                 else not (joined and word in _FOOD_TOO))
                and any(word in said and any(food <= common and head == last
                                             for food, last in foods)
                        for said, foods in _WITH.items())):
            continue
        if word in _DECIDES or word in food_claims.food_words() - _DESCRIBES:
            return DIFFERENT
        answer = UNSURE
    return answer


def maker(name: str, brand: str = "") -> str:
    """Who made it, if they are known for replacing foods and the name says nothing of it."""
    found = _MAKER.search(_plain(f"{brand or ''}, {name}"))
    if found and found[0] in _BRANDS and _unbranded(name, brand)[1]:
        return ""                                           # "Sunflower Oil" by Flora
    return found[0] if found and not said_by(name).claims else ""


def same_product(name: str, brand: str, group: str, other_brand: str, other_group: str) -> bool:
    """Whether two things of one name are one product. "Milk" by two dairies is; "Milk" by
    Oatly, or "Butter" in the group "Vegan", is not the ordinary one."""
    same_brand = _plain(brand) == _plain(other_brand)
    same_group = _plain(group) == _plain(other_group)
    try:
        sure, other_sure = (compare(name, name, b, "", g) >= SAME_FOOD
                            for b, g in ((brand, group), (other_brand, other_group)))
        if sure and other_sure:
            return True
        return (same_brand and sure == other_sure
                and said_by(name, "", "", group).claims == said_by(name, "", "", other_group).claims
                and (same_group or not group or not other_group))
    except ReferenceUnavailable:
        return same_brand and same_group


# In a brand these are no name either: "Cola" by "Coca-Cola Zero".
_SAYS_MORE = _set("diet zero low reduced lite light sodium carb sugar slim skinny")
# Groups that say where a thing is kept or what sort it is, and not that it is another food.
_SHELF = _set("""dairy baking bakery meat grocery tin tinned can jar cupboard pantry fridge
freezer frozen breakfast lunch dinner snack grain cereal basic staple essential produce condiment spice herb
seasoning drink beverage protein cow kid family home food other misc item shelf""")
# The same, unless the name alone does not say what it is: "Stock" in the group "Fish".
_BROAD = _set("""cheese pasta fish seafood poultry bread egg oil vegetable veg fruit
nut legume pulse bean sauce noodle sugar rice milk yogurt cream flour butter""")
_GENERIC = _set("""stock broth sauce soup pasta bread flour burger sausage mince spread paste
cream butter milk cheese yogurt oil noodle bacon ham egg rice chocolate pie curry pate sushi taco
salad sandwich wrap cracker crisp ravioli tortellini pizza quiche cake biscuit cookie pastry meal
stew casserole risotto tart roll dumpling dip filling stick finger nugget ball meatball cutlet""")
_NOT_FRESH = re.compile(r"\b(?:dried|ground|canned|tinned|powdered)\b", re.IGNORECASE)
_VEG_PEPPER = re.compile(r"\bpeppers\b|\b(?:red|green|yellow|orange|sweet|bell|romano)\b.*"
                         r"\bpepper\b", re.IGNORECASE)
_SPICE_PEPPER = re.compile(r"\b(?:black|white|ground|cracked|tellicherry)\b|peppercorn",
                           re.IGNORECASE)


# Bought fresh as often as dried, and one is no measure of the other. (Oregano is dried.)
_FRESH_OR_DRIED = re.compile(r"\b(?:ginger|coriander|cilantro|parsley|basil|mint|dill|chives?|"
                             r"tarragon|sage|thyme|rosemary|garlic|onions?)\b", re.IGNORECASE)


@lru_cache(maxsize=8192)
def _two_kinds(need: str, name: str, brand: str = "") -> bool:
    """Ginger is not ground ginger, and peppers are not black pepper."""
    if any(_BRANDS[b] == _foods(_SPICE_RACK) for b in _BRAND.findall(_plain(f"{brand}, {name}"))):
        name = f"ground {name}"

    def differ(one, other):
        return ((re.search(r"\bfresh\b", one, re.IGNORECASE) or _FRESH_OR_DRIED.search(one))
                and not _NOT_FRESH.search(one) and _NOT_FRESH.search(other)
                or _VEG_PEPPER.search(one) and (
                    _SPICE_PEPPER.search(other)
                    or re.search(r"\bpepper\b", other, re.IGNORECASE)
                    and not _VEG_PEPPER.search(other)))
    return bool(differ(need, name) or differ(name, need))


# What a tin is filled up with, and how much fat a mince has.
_FILLED_WITH = re.compile(r"\bin (?:(?:its |their )?own |natural )juice\b|\bin (?:spring |salted )?water\b"
                          r"|\bin brine\b|(?<=tomatoes )in (?:rich |thick )?tomato juice\b"
                          r"|\b[1-9]\d?(?:[.,]\d)?\s*% fat\b", re.IGNORECASE)
# "Pasta" may be any shape, and a person has to say whether this one will do.
_SHAPES_OF = {"pasta": _set("penne fusilli spaghetti macaroni linguine conchiglie farfalle "
                            "rigatoni tagliatelle orzo")}


@lru_cache(maxsize=8192)
def _open_question(name: str, brand: str, concept: str, family: str) -> bool:
    """Whether something beside the name leaves open what it is: "Milk" by Oatly, a brand on
    a food it is not known for, or "Milk" in the group "Soy"."""
    says_it = said_by(name).claims and _MAKER.search(_plain(f"{brand}, {name}"))
    if maker(name, brand) or not (says_it or _unbranded(name, brand)[1]):
        return True
    words = set(_plain(name).split())
    if set(_plain(brand).split()) & _SAYS_MORE - words:
        return True
    group = set(_plain(f"{concept} {family}").split()) - words - _HARMLESS - _SHELF
    if group & (food_claims._REPLACES | _DECIDES | {"dried", "powder"}) or group - (
            set() if words & _GENERIC else _BROAD) - _DESCRIBES:
        return True
    if said_by(name).claims:
        return False
    unknown = set(_BRAND.sub(" ", _plain(brand)).split()) - _HARMLESS
    return bool(unknown and words & _REPLACED)


def _part_of_a_word(one, other) -> bool:
    """"Vollmilch" and "Milch": a language that writes two words as one. Not "eggplant"."""
    return any(len(a) > 2 and a != b and a in b and b not in food_claims.food_words()
               for x, y in ((one, other), (other, one)) for a in x for b in y)


def glued(need: str, name: str) -> set[str]:
    """The words of `name` that only hold a word of the need inside: "erdnussbutter" for
    "butter". Nobody has read the rest of them."""
    asked, there = set(_plain(need).split()), set(_plain(name).split())
    return {w for w in there - asked for a in asked - there
            if len(a) > 2 and a in w and w not in food_claims.food_words()}


def _compare(need: str, name: str, brand: str = "", concept: str = "", family: str = "") -> int:
    from .food_queue import without_brand
    if not _plain(need) or not _plain(name):                # an emoji, say
        return SAME_WORDS if need.strip() == name.strip() else DIFFERENT
    need = without_brand(need, brand) or need
    one, other = _words(need), _words(name, brand)
    common = one & other
    shape = any(one - _HARMLESS == {food} and other - _HARMLESS and other - _HARMLESS <= shapes
                for food, shapes in _SHAPES_OF.items())
    if not common and not shape and not _part_of_a_word(one, other) and not same_name(need, name):
        return DIFFERENT
    if not claims_agree(need, name, brand, concept, family):
        return DIFFERENT
    if one and one == other:
        return SAME_WORDS if _last(need, common) == _last(name, common) else DIFFERENT
    if same_name(need, name):                               # "corn flour" and "cornflour"
        return DIFFERENT if (other - one) & (_DECIDES | food_claims._REPLACES) else SAME_WORDS
    foods = common - _HARMLESS
    if not common:
        return UNSURE                                       # "Vollmilch" and "Milch"
    if not foods or _last(need, foods) != _last(name, foods):
        return DIFFERENT
    head = _last(need, foods)
    asked_only, there_only = one - other - _ONLY_ASKED, other - one - _ONLY_THERE.get(head, set())
    answer = min(_judge(asked_only, common, head, need),
                 _judge(there_only, common, head, name))
    if answer != SAME_FOOD:
        return answer
    # Both say something of the kind, and not the same: "red onion" and "white onion".
    kinds = [words - _HARMLESS - _PREPARED for words in (asked_only, there_only)]
    if all(kinds) and kinds[0] | kinds[1] != {"ground", "mince"}:
        return DIFFERENT
    return SAME_FOOD


def compare(need: str, name: str, brand: str = "", concept: str = "", family: str = "") -> int:
    """Does having `name` cover a need for `need`? One of the four answers above."""
    need, name = (_FILLED_WITH.sub(" ", n or "").strip() or n for n in (need, name))
    answer = _compare(need, name, brand, concept, family)
    if answer >= SAME_FOOD and (
            _two_kinds(need, name, brand)
            or _open_question(name, brand, concept, family)):
        return UNSURE
    return answer


def claims_apart(need: str, name: str, brand: str = "", concept: str = "",
                 family: str = "") -> tuple[frozenset, frozenset]:
    """(claims only the need makes, claims only the product makes). A plant drink is vegan
    without saying so.

    A group can be filled in by itself, so it may say that a product is something else
    ("Butter" in the group "Vegan"), and never that it is what was asked for."""
    def uncovered(claims, by):
        plants = {c for c in by if " " in c and not c.endswith("butter")}
        return frozenset(c for c in claims if c not in by and not _says(c, by, plants))
    asked = said_by(need).claims
    return (uncovered(asked, said_by(name, brand).claims),
            uncovered(said_by(name, brand, concept, family).claims, asked))


def claims_agree(need: str, name: str, brand: str = "", concept: str = "",
                 family: str = "") -> bool:
    """Neither says what the other does not."""
    return not any(claims_apart(need, name, brand, concept, family))
