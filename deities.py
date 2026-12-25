"""Visual descriptions (traditional iconography) of the main Hindu gods and story characters.

Used by generate_short.py:
  * context_for(text)  -> descriptions handed to Gemini so it writes accurate image prompts
  * enrich(prompt)     -> appends the correct look of every god named in an image prompt

To add or fix a god, edit or copy one block in DEITIES:
  key        unique short name
  aliases    names that should trigger it (lowercase; English, a few Telugu)
  marker     a word that, if already in the prompt, means the look is already described
  supersedes keys that must NOT be added when this one is present (e.g. Narasimha replaces Vishnu)
  visual     what the image AI should draw
"""
import re

DEITIES = [
    # ------------------------------------------------------------------ Trimurti and avatars
    {
        "key": "vishnu",
        "aliases": ["vishnu", "narayana", "mahavishnu", "srihari", "విష్ణు"],
        "marker": "kaustubha",
        "supersedes": [],
        "visual": (
            "Lord Vishnu: deep blue skin like a rain cloud, four arms: a white spiral conch shell in the upper left hand, a glowing golden spinning discus ring on a finger of the upper right hand, a mace in the lower right hand, a pink lotus in the lower left hand, "
            "tall golden crown, yellow silk dhoti, Kaustubha jewel and Srivatsa mark on the chest, garland of forest flowers, "
            "gold earrings, white and red U-shaped Vaishnava tilak, serene smiling face; shown standing on a lotus "
            "or reclining on the many-hooded serpent Adisesha on the milky ocean with Goddess Lakshmi at his feet"
        ),
    },
    {
        "key": "narasimha",
        "aliases": ["narasimha", "narasimhaswamy", "narasingha", "nrusimha", "man-lion", "నరసింహ"],
        "marker": "mane",
        "supersedes": ["vishnu"],
        "visual": (
            "Lord Narasimha, the man-lion avatar of Vishnu: powerful muscular human body with a fierce lion head, "
            "huge golden mane, glowing wide eyes, open mouth with curved fangs, long sharp claws, golden-orange skin, "
            "four arms with a conch and a discus in the upper hands, gold crown, flower garlands, a full yellow silk dhoti covering the waist and legs down to the ankles, "
            "fiery divine aura, emerging from a carved stone pillar, stylized devotional art with no blood and no gore"
        ),
    },
    {
        "key": "venkateswara",
        "aliases": ["venkateswara", "venkateshwara", "venkateswar", "balaji", "srinivasa", "tirupati", "tirumala", "వేంకటేశ్వర", "వెంకటేశ్వర"],
        "marker": "namam",
        "supersedes": ["vishnu"],
        "visual": (
            "Lord Venkateswara (Balaji) of Tirumala: standing straight on a lotus pedestal, dark deep-blue stone-like skin, "
            "tall cylindrical gold crown (kiritam), thick white namam on the forehead with a saffron mark in the middle that partly covers the eyes, "
            "four arms: Sudarshana discus in the upper right hand, conch in the upper left hand, lower right hand in boon-giving varada mudra "
            "pointing to his lotus feet, lower left hand resting on the hip; golden makara earrings, heavy gold and diamond necklaces, "
            "small figures of Goddess Lakshmi and Padmavati on his chest, yellow-gold pitambara dhoti, thick flower garlands, "
            "glowing oil lamps in the temple sanctum"
        ),
    },
    {
        "key": "shiva",
        "aliases": ["shiva", "siva", "mahadeva", "shankara", "eshwara", "ishwara", "neelakanta", "rudra", "shambhu", "శివ"],
        "marker": "crescent",
        "supersedes": [],
        "visual": (
            "Lord Shiva: calm ash-smeared pale bluish-white body, blue throat, long matted hair in a high topknot with a crescent moon "
            "and the river Ganga flowing from it, third eye on the forehead, three horizontal ash lines on the forehead, cobra around the neck, "
            "rudraksha beads, tiger-skin garment, trident with a small damaru drum, meditative serene face, "
            "seated on a tiger skin on snowy Mount Kailash with Nandi the bull nearby"
        ),
    },
    {
        "key": "bhairava",
        "aliases": ["bhairava", "kalabhairava", "kala bhairava"],
        "marker": "dog",
        "supersedes": ["shiva"],
        "visual": (
            "Kala Bhairava, fierce form of Shiva: dark body, wild matted hair, large glaring eyes and fangs, garland of skulls, "
            "trident and drum in hand, a dog standing beside him, blazing aura, stylized devotional art with no blood and no gore"
        ),
    },
    {
        "key": "brahma",
        "aliases": ["brahma"],
        "marker": "four faces",
        "supersedes": [],
        "visual": (
            "Lord Brahma: four faces looking in four directions, long white beard, red-golden skin, four arms holding the Vedas, "
            "a water pot, a rosary and a ladle, seated on a lotus, matted hair crown, white dhoti, a white swan nearby"
        ),
    },
    # ------------------------------------------------------------------ Vishnu's other avatars and forms
    {
        "key": "rama",
        "aliases": ["rama", "sri rama", "ramachandra", "raghava", "raghurama"],
        "marker": "kodanda",
        "supersedes": ["vishnu"],
        "visual": (
            "Lord Rama: noble calm young prince with dark blue-green skin, holding the Kodanda bow and an arrow, gold crown, "
            "yellow dhoti, gold ornaments, tilak on the forehead, serene compassionate face; with Sita and Lakshmana beside him "
            "and Hanuman kneeling at his feet"
        ),
    },
    {
        "key": "krishna",
        "aliases": ["krishna", "gopala", "kanhaiya", "murali", "balakrishna", "కృష్ణ"],
        "marker": "peacock feather",
        "supersedes": ["vishnu"],
        "visual": (
            "Lord Krishna: youthful with dark blue cloud-coloured skin, a peacock feather in his curly hair and crown, "
            "playing a bamboo flute, yellow silk dhoti, garland of forest flowers, gold ornaments, sandalwood tilak, "
            "gentle mischievous smile; with cows and cowherds, or as the charioteer of Arjuna with white horses"
        ),
    },
    {
        "key": "kurma",
        "aliases": ["kurma", "tortoise avatar"],
        "marker": "shell",
        "supersedes": ["vishnu"],
        "visual": (
            "Kurma, the tortoise avatar of Vishnu: a giant golden tortoise in the milky ocean carrying Mount Mandara on its shell, "
            "with a blue-skinned four-armed Vishnu glowing above it"
        ),
    },
    {
        "key": "varaha",
        "aliases": ["varaha"],
        "marker": "tusks",
        "supersedes": ["vishnu"],
        "visual": (
            "Varaha, the boar avatar of Vishnu: giant blue-black boar-headed man with strong tusks, lifting Goddess Earth (Bhudevi) "
            "on his tusks out of the cosmic ocean, four arms with conch and discus, gold crown"
        ),
    },
    {
        "key": "vamana",
        "aliases": ["vamana", "trivikrama"],
        "marker": "umbrella",
        "supersedes": ["vishnu"],
        "visual": (
            "Vamana, the dwarf avatar of Vishnu: a small young Brahmin boy with a sacred thread, shaved head with a tuft, "
            "carrying an umbrella and a water pot; in the Trivikrama form he is a giant cosmic figure striding across the sky"
        ),
    },
    {
        "key": "parashurama",
        "aliases": ["parashurama", "parasurama"],
        "marker": "axe",
        "supersedes": ["vishnu"],
        "visual": (
            "Parashurama: muscular ascetic warrior with matted hair and a beard, saffron clothes, holding a large axe, fierce but wise face"
        ),
    },
    {
        "key": "mohini",
        "aliases": ["mohini"],
        "marker": "amrita",
        "supersedes": ["vishnu"],
        "visual": (
            "Mohini, the enchanting female form of Vishnu: a graceful beautiful woman in a golden-yellow saree with flowers in her hair, "
            "gold jewelry and a dance pose, holding a golden pot of amrita"
        ),
    },
    {
        "key": "dhanvantari",
        "aliases": ["dhanvantari"],
        "marker": "physician",
        "supersedes": ["vishnu"],
        "visual": (
            "Dhanvantari, the divine physician: blue-skinned god holding a golden pot of amrita, a conch, a discus and healing herbs, "
            "yellow dhoti, gold crown"
        ),
    },
    # ------------------------------------------------------------------ Goddesses
    {
        "key": "lakshmi",
        "aliases": ["lakshmi", "mahalakshmi", "sridevi", "లక్ష్మి"],
        "marker": "elephants",
        "supersedes": [],
        "visual": (
            "Goddess Lakshmi: radiant golden-fair goddess seated on a pink lotus, red silk saree with gold border, gold crown and jewelry, "
            "four arms with two lotuses, one hand pouring gold coins and one hand blessing, two white elephants showering water on her, serene smile"
        ),
    },
    {
        "key": "padmavati",
        "aliases": ["padmavati", "padmavathi", "alamelu", "alamelumanga", "mangamma"],
        "marker": "two lotus",
        "supersedes": [],
        "visual": (
            "Goddess Padmavati (Alamelu Mangamma): golden-fair gentle goddess seated on a lotus holding two lotus flowers, "
            "red and gold silk saree, gold crown and jewelry, kind smile"
        ),
    },
    {
        "key": "saraswati",
        "aliases": ["saraswati", "sarasvati", "vani", "sharada"],
        "marker": "veena",
        "supersedes": [],
        "visual": (
            "Goddess Saraswati: serene fair goddess in a pure white saree seated on a white lotus, playing the veena, "
            "holding a palm-leaf manuscript and a crystal rosary, a white swan and a peacock nearby, gentle wise smile, gold jewelry"
        ),
    },
    {
        "key": "parvati",
        "aliases": ["parvati", "parvathi", "uma", "gauri", "shailaja"],
        "marker": "kumkum",
        "supersedes": [],
        "visual": (
            "Goddess Parvati: radiant fair-golden complexion, red silk saree with gold border, gold crown and jewelry, "
            "red kumkum bindi, gentle lotus-like eyes, compassionate smile, flowers in her hair"
        ),
    },
    {
        "key": "durga",
        "aliases": ["durga", "ambika", "mahishasuramardini", "chamundi", "bhavani", "jagadamba"],
        "marker": "eight arms",
        "supersedes": ["parvati"],
        "visual": (
            "Goddess Durga: radiant powerful goddess with eight arms holding a trident, discus, conch, sword, bow, mace, lotus and spear, "
            "red silk saree, gold crown and jewelry, red tilak, calm fearless face, riding a golden lion, "
            "stylized devotional art with no blood and no gore"
        ),
    },
    {
        "key": "kali",
        "aliases": ["kali", "kalika"],
        "marker": "skulls",
        "supersedes": ["parvati"],
        "visual": (
            "Goddess Kali: dark blue-black skin, wild flowing hair, wide eyes with the red tongue out, garland of skulls, four arms with a sword and a bowl, "
            "standing over Shiva, fierce yet motherly, stylized devotional art with no blood and no gore"
        ),
    },
    {
        "key": "sita",
        "aliases": ["sita"],
        "marker": "bindi",
        "supersedes": [],
        "visual": (
            "Goddess Sita: fair golden complexion, gentle serene face, red or yellow silk saree with gold border, gold jewelry, red bindi, "
            "long dark braided hair, holding a lotus"
        ),
    },
    {
        "key": "radha",
        "aliases": ["radha"],
        "marker": "kadamba",
        "supersedes": [],
        "visual": (
            "Radha: fair golden complexion, beautiful young cowherd woman in a blue and pink silk saree, flowers and gold jewelry, devoted loving eyes, "
            "beside Krishna under a Kadamba tree"
        ),
    },
    {
        "key": "kubera",
        "aliases": ["kubera", "kuber", "కుబేర", "కుబేరుడు"],
        "marker": "treasure pot",
        "supersedes": [],
        "visual": (
            "Kubera, lord of sacred wealth: stout benevolent deity with golden-fair skin, ornate gold crown and jewels, "
            "rich silk dhoti, holding a treasure pot (nidhi) and mace, glowing temple treasury aura"
        ),
    },
    # ------------------------------------------------------------------ Family of Shiva, Hanuman, other gods
    {
        "key": "ganesha",
        "aliases": ["ganesha", "ganesh", "ganapati", "vinayaka", "vigneshwara", "గణేశ"],
        "marker": "tusk",
        "supersedes": [],
        "visual": (
            "Lord Ganesha: elephant head with one full tusk and one broken tusk, large ears, kind eyes, big round belly, red-orange skin, "
            "four arms holding a modak sweet, an axe and a noose with one hand in blessing, serpent as sacred thread, gold crown, "
            "red dhoti, a small mouse at his feet, seated on a lotus"
        ),
    },
    {
        "key": "subrahmanya",
        "aliases": ["subrahmanya", "subramanya", "murugan", "kartikeya", "kumaraswamy", "skanda", "shanmukha"],
        "marker": "spear",
        "supersedes": [],
        "visual": (
            "Lord Subrahmanya (Murugan): handsome youthful god with golden-bronze skin, holding the divine spear (vel), gold crown, "
            "rudraksha beads, simple dhoti, a peacock beside him, consorts Valli and Devasena nearby"
        ),
    },
    {
        "key": "ayyappa",
        "aliases": ["ayyappa", "ayyappan", "manikanta", "hariharaputra", "sabarimala"],
        "marker": "yogapatta",
        "supersedes": [],
        "visual": (
            "Lord Ayyappa: young ascetic god seated in the yogapatta pose with a cloth band around his crossed knees, right hand in chin mudra, "
            "small gold bell at the neck, crown, sandalwood tilak, rudraksha and tulasi beads, a tiger beside him, Sabarimala forest hills"
        ),
    },
    {
        "key": "dattatreya",
        "aliases": ["dattatreya", "datta"],
        "marker": "three heads",
        "supersedes": [],
        "visual": (
            "Lord Dattatreya: three heads (Brahma, Vishnu and Shiva) and six arms, ascetic with ash and matted hair, holding a trident, drum, conch, "
            "discus, water pot and rosary, a cow and four dogs behind him, forest hermitage"
        ),
    },
    {
        "key": "hanuman",
        "aliases": ["hanuman", "anjaneya", "maruti", "bajrangbali", "anjaneyaswamy", "హనుమ"],
        "marker": "monkey",
        "supersedes": [],
        "visual": (
            "Lord Hanuman: powerful muscular monkey-faced devotee, saffron-vermilion body, red loincloth, gold armlets and earrings, "
            "long curled tail, holding a mace, shown with folded hands bowing to Rama, or carrying the Sanjeevani mountain through the sky"
        ),
    },
    {
        "key": "surya",
        "aliases": ["surya", "suryanarayana", "aditya", "bhaskara"],
        "marker": "seven horses",
        "supersedes": [],
        "visual": (
            "Lord Surya: radiant golden-red sun god with a glowing halo, two hands holding lotus flowers, ruby-red garments, "
            "riding a golden chariot drawn by seven horses with charioteer Aruna, blazing light rays"
        ),
    },
    {
        "key": "yama",
        "aliases": ["yama", "yamadharmaraja"],
        "marker": "buffalo",
        "supersedes": [],
        "visual": (
            "Yama, god of death: dark-skinned stern king in dark red robes with a tall crown, holding a noose and a mace, riding a black water buffalo"
        ),
    },
    # ------------------------------------------------------------------ Sacred beings and objects
    {
        "key": "garuda",
        "aliases": ["garuda"],
        "marker": "eagle",
        "supersedes": [],
        "visual": (
            "Garuda: mighty eagle-man with a golden-red body, white face with a sharp beak, large golden wings, gold crown and jewelry, folded hands"
        ),
    },
    {
        "key": "adisesha",
        "aliases": ["adisesha", "shesha", "sheshanaga", "adishesha"],
        "marker": "hoods",
        "supersedes": [],
        "visual": (
            "Adisesha: giant cosmic serpent with five to seven cobra hoods spread like a canopy, silvery-white scales with gold, coiled as a bed on the milky ocean"
        ),
    },
    {
        "key": "vasuki",
        "aliases": ["vasuki"],
        "marker": "rope",
        "supersedes": [],
        "visual": (
            "Vasuki: giant serpent king with a glowing jewelled hood, wrapped around a mountain as a churning rope"
        ),
    },
    {
        "key": "nandi",
        "aliases": ["nandi"],
        "marker": "bell",
        "supersedes": [],
        "visual": "Nandi: large white bull with gold ornaments and a bell necklace, lying before Shiva",
    },
    {
        "key": "lingam",
        "aliases": ["lingam", "shivalinga", "shiva linga"],
        "marker": "bilva",
        "supersedes": [],
        "visual": (
            "Shiva lingam: smooth black stone lingam on a round base with three white ash stripes, bilva leaves, flowers and a water pot dripping above it"
        ),
    },
    {
        "key": "samudra_manthan",
        "aliases": ["samudra manthan", "samudra manthana", "churning of the ocean", "ocean of milk", "kshirasagara"],
        "marker": "rocky",
        "supersedes": [],
        "visual": (
            "Samudra Manthan, the churning of the milky ocean: Mount Mandara (a huge rocky forested mountain, not a temple) used as the churning rod standing on the back of a giant golden tortoise, "
            "the serpent Vasuki wrapped round it as the rope, gods pulling one end and demons the other, waves of white milk, divine treasures rising"
        ),
    },
    # ------------------------------------------------------------------ Story characters
    {
        "key": "prahlada",
        "aliases": ["prahlada", "prahlad"],
        "marker": "tulasi",
        "supersedes": [],
        "visual": (
            "Prahlada: a gentle young boy about eight years old, devout, folded hands, tilak on the forehead, simple dhoti and tulasi beads, "
            "peaceful glowing face, in prayer"
        ),
    },
    {
        "key": "hiranyakashipu",
        "aliases": ["hiranyakashipu", "hiranyakasipu", "hiranyakashyap"],
        "marker": "horns",
        "supersedes": [],
        "visual": (
            "Hiranyakashipu: towering demon king with dark skin, thick moustache, golden crown with curved horns, heavy gold armour and jewelry, "
            "fierce arrogant expression, on a grand palace throne"
        ),
    },
    {
        "key": "markandeya",
        "aliases": ["markandeya", "markandeyudu"],
        "marker": "rudraksha",
        "supersedes": [],
        "visual": (
            "Markandeya: a young boy sage of sixteen with matted hair and rudraksha beads, ash on his forehead, clinging to a Shiva lingam in devotion"
        ),
    },
    {
        "key": "arjuna",
        "aliases": ["arjuna"],
        "marker": "gandiva",
        "supersedes": [],
        "visual": (
            "Arjuna: heroic warrior prince with fair-brown skin, golden crown and armour, holding the Gandiva bow, standing in a chariot "
            "drawn by white horses with a Hanuman banner flying"
        ),
    },
    {
        "key": "vakula",
        "aliases": ["vakula", "vakula devi", "vakulamata"],
        "marker": "grey hair",
        "supersedes": [],
        "visual": (
            "Vakula Devi: kind elderly mother in a simple cotton saree, grey hair in a bun, tilak, gentle loving face, caring for the young Srinivasa"
        ),
    },
    {
        "key": "narada",
        "aliases": ["narada"],
        "marker": "veena",
        "supersedes": [],
        "visual": (
            "Narada Muni: wandering sage with a tuft of hair, white and saffron clothes, tulasi beads, a veena in one hand and small cymbals in the other, "
            "playful knowing smile"
        ),
    },
]


def _hit(alias: str, text: str) -> bool:
    """ASCII names must match as whole words; Telugu names match as plain substrings."""
    if alias.isascii():
        return re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", text) is not None
    return alias in text


def matches(text: str) -> list[dict]:
    t = (text or "").lower()
    found = [e for e in DEITIES if any(_hit(a, t) for a in e["aliases"])]
    dropped = {s for e in found for s in e.get("supersedes", [])}
    return [e for e in found if e["key"] not in dropped]


def context_for(text: str, limit: int = 8) -> str:
    """Bullet list of descriptions for every god or character mentioned in the episode text."""
    items = matches(text)[:limit]
    return "\n".join(f"- {e['visual']}" for e in items)


def _first_pos(entry: dict, low: str) -> int:
    best = len(low) + 1
    for a in entry["aliases"]:
        if a.isascii():
            m = re.search(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])", low)
            pos = m.start() if m else None
        else:
            pos = low.find(a) if a in low else None
        if pos is not None:
            best = min(best, pos)
    return best


def extras_for(prompt: str, limit: int = 4, budget: int = 1300) -> str:
    """Correct appearance of each god named in an image prompt.

    Gods are added in the order they are mentioned, skipped if the prompt already describes them,
    and the total stays within `budget` characters so the whole prompt fits the image model's limit."""
    low = (prompt or "").lower()
    head = "Accurate sacred iconography: "
    room = budget - len(head)
    chosen = []
    for e in sorted(matches(prompt), key=lambda e: _first_pos(e, low)):
        if e["marker"].lower() in low:
            continue
        if len(chosen) >= limit or len(e["visual"]) + 1 > room:
            continue
        chosen.append(e["visual"])
        room -= len(e["visual"]) + 1
    return (head + " ".join(chosen)) if chosen else ""


def enrich(prompt: str, limit: int = 3) -> str:
    """Prompt plus the extras (kept for convenience)."""
    extra = extras_for(prompt, limit)
    return f"{prompt.rstrip('. ')}. {extra}" if extra else prompt
