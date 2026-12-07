"""Decision-maker name plausibility, testimonial filtering, and page extraction guard."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Sequence

from openprospect.contracts import RefusalReceipt, canonicalize_url
from openprospect.ports import RetainedPage
from openprospect.spine import normalize_domain

# Generous positive given-name set (strictly vetted, no org/place/role tokens).
GIVEN_NAMES: frozenset[str] = frozenset(
    {
        "aaliyah", "aaron", "abby", "abdul", "abe", "abigail", "abraham", "ada",
        "adam", "adele", "adrian", "adriana", "adrienne", "agnes", "aida", "aileen",
        "aimee", "aisha", "al", "alain", "alan", "alana", "albert", "alberto",
        "alden", "alec", "alejandra", "alejandro", "alena", "alessandra", "alex",
        "alexa", "alexander", "alexandra", "alexis", "alfred", "alfredo", "ali",
        "alice", "alicia", "alina", "alisa", "alisha", "alison", "alissa", "allan",
        "allen", "allison", "allyson", "alma", "alonso", "alton", "alvaro", "alvin",
        "amanda", "amari", "amaya", "amber", "amelia", "amir", "amos", "amy", "ana",
        "anastasia", "andre", "andrea", "andres", "andrew", "andy", "angel", "angela",
        "angelica", "angelina", "angelo", "angie", "anika", "anita", "ann", "anna",
        "annabelle", "anne", "annette", "annie", "annika", "anthony", "antoine",
        "anton", "antonia", "antonio", "april", "araceli", "archie", "ariana", "ariel",
        "arlene", "armand", "armando", "arnold", "aron", "arthur", "arturo", "ashley",
        "ashton", "aubrey", "audra", "audrey", "august", "austin", "autumn", "ava",
        "avery", "ayla", "bailey", "barbara", "barney", "barrett", "barry", "bart",
        "barton", "basil", "beatrice", "beau", "becky", "belinda", "ben", "benjamin",
        "bennett", "benny", "bernadette", "bernard", "bernice", "bert", "bertha",
        "beth", "bethany", "betsy", "betty", "beverly", "bianca", "bill", "billie",
        "billy", "blaine", "blair", "blake", "blanca", "bob", "bobbie", "bobby",
        "bonnie", "boris", "boyd", "brad", "braden", "bradford", "bradley", "brady",
        "brandi", "brandon", "brandy", "breanna", "brenda", "brendan", "brent",
        "bret", "brett", "brian", "briana", "brianna", "bridget", "brigitte",
        "britney", "brittany", "brock", "brody", "brooke", "brooklyn", "bruce",
        "bruno", "bryan", "bryant", "bryce", "bryson", "bud", "buddy", "burt",
        "burton", "byron", "cade", "caden", "caitlin", "caitlyn", "cal", "caleb",
        "calvin", "cameron", "camila", "camille", "candace", "candice", "cara",
        "carey", "carissa", "carl", "carla", "carlo", "carlos", "carlton", "carly",
        "carmen", "carol", "carole", "carolina", "caroline", "carolyn", "carrie",
        "carson", "carter", "casey", "cassandra", "cassidy", "cassie", "catalina",
        "catherine", "cathleen", "cathy", "cecelia", "cecil", "cecilia", "cedric",
        "celeste", "celia", "cesar", "chad", "chadwick", "chance", "chandra",
        "charlene", "charles", "charlie", "charlotte", "chase", "chelsea", "cheryl",
        "chester", "chloe", "chris", "christian", "christie", "christina",
        "christine", "christopher", "christy", "cindy", "claire", "clara", "clare",
        "clarence", "clark", "claude", "claudia", "clay", "clayton", "clement",
        "cliff", "clifford", "clifton", "clint", "clinton", "clyde", "cody", "colby",
        "cole", "colin", "colleen", "collin", "colton", "connie", "connor", "conor",
        "conrad", "constance", "cooper", "cora", "corbin", "corey", "corinne",
        "cornelius", "cory", "courtney", "craig", "cristina", "crystal", "cullen",
        "curt", "curtis", "cynthia", "cyril", "cyrus", "daisy", "dale", "dalia",
        "dallas", "dalton", "damian", "damien", "damon", "dan", "dana", "dane",
        "daniel", "daniela", "danielle", "danny", "dante", "daphne", "darby", "darcy",
        "daren", "darian", "darin", "dario", "darius", "darla", "darlene", "darrell",
        "darren", "darrin", "darryl", "daryl", "dave", "david", "davis", "dawn",
        "dawson", "dayna", "dean", "deana", "deb", "debbie", "deborah", "debra",
        "dee", "deena", "deirdre", "delbert", "delia", "della", "delores",
        "demetrius", "denise", "dennis", "denny", "deon", "derek", "derrick",
        "desiree", "desmond", "devin", "devon", "dewayne", "dewey", "dexter", "diana",
        "diane", "dianna", "dianne", "diego", "dillon", "dina", "dino", "dion",
        "dixie", "dolly", "dolores", "domingo", "dominic", "dominick", "dominique",
        "don", "donald", "donna", "donnie", "donovan", "dora", "doreen", "doris",
        "dorothea", "dorothy", "doug", "douglas", "doyle", "drew", "duane", "dudley",
        "duke", "dustin", "dwayne", "dwight", "dylan", "earl", "earnest", "ebony",
        "ed", "eddie", "eden", "edgar", "edie", "edison", "edith", "edmond", "edmund",
        "edna", "eduardo", "edward", "edwin", "eileen", "elaine", "elbert", "eldon",
        "eleanor", "elena", "eli", "eliana", "elias", "elijah", "elinor", "elisa",
        "elisabeth", "elise", "elisha", "eliza", "elizabeth", "ella", "elle", "ellen",
        "ellie", "elliot", "elliott", "ellis", "elmer", "eloise", "elsa", "elsie",
        "elton", "elva", "elvin", "elvira", "elvis", "elyse", "emanuel", "emerson",
        "emery", "emil", "emilia", "emilio", "emily", "emma", "emmanuel", "emmett",
        "enid", "enoch", "enrique", "enzo", "ephraim", "eric", "erica", "erich",
        "erick", "erik", "erika", "erin", "erma", "ernest", "ernestine", "ernesto",
        "ernie", "errol", "ervin", "erwin", "esmeralda", "esperanza", "esteban",
        "estelle", "esther", "ethan", "ethel", "etta", "eugene", "eugenia", "eunice",
        "eva", "evan", "evangeline", "eve", "evelyn", "everett", "evie", "ezekiel",
        "ezra", "fabian", "faith", "fannie", "farah", "fatima", "fausto", "fay",
        "faye", "federico", "felicia", "felicity", "felipe", "felix", "ferdinand",
        "fern", "fernanda", "fernando", "fidel", "fiona", "fletcher", "flora",
        "florence", "floyd", "forrest", "foster", "frances", "francesca", "francine",
        "francis", "francisco", "franco", "frank", "frankie", "franklin", "fred",
        "freda", "freddie", "frederic", "frederick", "freida", "frida", "frieda",
        "fritz", "gabriel", "gabriela", "gabriella", "gabrielle", "gail", "gale",
        "galen", "garrett", "gary", "gavin", "gayle", "gene", "geneva", "genevieve",
        "geoff", "geoffrey", "george", "georgette", "georgia", "georgina", "gerald",
        "geraldine", "gerard", "gerardo", "gerry", "gertrude", "gianna", "gil",
        "gilbert", "gilberto", "gilda", "giles", "gillian", "gina", "ginger", "ginny",
        "gino", "giovanni", "gisela", "giselle", "gladys", "glen", "glenda", "glenn",
        "gloria", "gonzalo", "gordon", "grace", "gracie", "graciela", "graham",
        "grant", "greg", "gregg", "gregorio", "gregory", "greta", "gretchen",
        "guadalupe", "guillermo", "gus", "gustavo", "gwen", "gwendolyn", "hailey",
        "hal", "haley", "hallie", "hana", "hank", "hanna", "hannah", "hans", "harlan",
        "harley", "harmony", "harold", "harriet", "harris", "harrison", "harry",
        "harvey", "hassan", "hattie", "hayden", "hayley", "hazel", "heath", "heather",
        "hector", "heidi", "helen", "helena", "helene", "helga", "henrietta", "henry",
        "herbert", "herman", "herschel", "hester", "hilda", "hilton", "hiram",
        "holden", "hollie", "holly", "homer", "hope", "horace", "horacio", "houston",
        "howard", "hugh", "hugo", "humberto", "hunter", "ian", "ida", "ignacio",
        "ilana", "ilene", "imelda", "imogene", "ina", "indira", "ines", "inez",
        "inga", "ingrid", "ira", "irena", "irene", "irina", "iris", "irma", "irvin",
        "irving", "isaac", "isabel", "isabella", "isabelle", "isadora", "isaiah",
        "isidro", "ismael", "isobel", "israel", "ivan", "ivonne", "ivy", "jack",
        "jackie", "jackson", "jaclyn", "jacob", "jacqueline", "jacquelyn", "jada",
        "jade", "jaime", "jake", "jamal", "james", "jamey", "jamie", "jamison", "jan",
        "jana", "jane", "janell", "janelle", "janet", "janette", "janice", "janie",
        "janine", "janis", "janna", "jared", "jarod", "jarrett", "jarrod", "jasmin",
        "jasmine", "jason", "jasper", "javier", "jay", "jayden", "jayme", "jayne",
        "jayson", "jean", "jeanette", "jeanie", "jeanine", "jeanna", "jeanne",
        "jeannette", "jeannie", "jeannine", "jed", "jeff", "jefferson", "jeffery",
        "jeffrey", "jen", "jena", "jenna", "jennie", "jennifer", "jenny", "jerald",
        "jeremiah", "jeremy", "jeri", "jermaine", "jerome", "jerry", "jess",
        "jessica", "jessie", "jesus", "jill", "jillian", "jim", "jimmy", "jo", "joan",
        "joann", "joanna", "joanne", "joaquin", "jodi", "jodie", "jody", "joe",
        "joel", "joelle", "joey", "johanna", "john", "johnathan", "johnny", "jon",
        "jonah", "jonas", "jonathan", "joni", "jordan", "jorge", "jose", "josef",
        "josefina", "joselyn", "joseph", "josephine", "josh", "joshua", "josiah",
        "josie", "joy", "joyce", "juan", "juana", "juanita", "jude", "judi", "judith",
        "judy", "jules", "julia", "julian", "juliana", "julianne", "julie", "julien",
        "juliet", "juliette", "julio", "julius", "june", "junior", "justin",
        "justina", "justine", "kai", "kaila", "kaitlin", "kaitlyn", "kaleb", "kaley",
        "kali", "kamala", "kandace", "kane", "kara", "kareem", "karen", "kari",
        "karim", "karin", "karina", "karissa", "karl", "karla", "karly", "karmen",
        "karol", "karyn", "kasey", "kassandra", "kate", "katelin", "katelyn",
        "katherine", "kathleen", "kathryn", "kathy", "katia", "katie", "katina",
        "katlyn", "katrina", "katy", "kay", "kayla", "kaylee", "kayleigh", "keely",
        "keiko", "keira", "keisha", "keith", "kelley", "kelli", "kellie", "kelly",
        "kelsey", "kelvin", "ken", "kendall", "kendra", "kendrick", "kenneth",
        "kenny", "kent", "kenton", "kera", "keri", "kerri", "kerrie", "kerry",
        "keshia", "kevin", "khadijah", "khalid", "kia", "kiana", "kiara", "kiera",
        "kiersten", "kiley", "kim", "kimberlee", "kimberley", "kimberly", "kira",
        "kirby", "kirk", "kirsten", "kirstin", "kit", "kitty", "klara", "kory",
        "kourtney", "kris", "krishna", "krista", "kristen", "kristi", "kristian",
        "kristie", "kristin", "kristina", "kristine", "kristofer", "kristopher",
        "kristy", "krystal", "kunal", "kurt", "kurtis", "kyla", "kyle", "kylee",
        "kyler", "kylie", "kyra", "lacey", "laci", "lacy", "laila", "laine", "lana",
        "lance", "lane", "lani", "lara", "larisa", "larissa", "larry", "laura",
        "laurel", "lauren", "laurence", "lauretta", "lauri", "laurie", "lauryn",
        "laverne", "lavinia", "lawrence", "layla", "layne", "lazaro", "lea", "leah",
        "leandra", "leanne", "lee", "leeann", "leila", "leilani", "lela", "leland",
        "lena", "lenny", "lenora", "lenore", "leo", "leon", "leona", "leonard",
        "leonie", "leonor", "leonora", "leroy", "les", "lesley", "leslie", "lester",
        "leticia", "letitia", "levi", "lewis", "lexi", "lexie", "liam", "liana",
        "libby", "lidia", "lila", "lilian", "lillian", "lillie", "lilly", "lily",
        "lin", "lina", "lincoln", "linda", "lindsay", "lindsey", "lindy", "linnea",
        "lisa", "lisbeth", "lise", "lisette", "livia", "liz", "liza", "lizbeth",
        "lizette", "lizzie", "lloyd", "logan", "lois", "lola", "lolita", "lon",
        "lonnie", "lora", "loraine", "lorelei", "loren", "lorena", "lorenzo",
        "loretta", "lori", "lorie", "lorna", "lorraine", "lorri", "lorrie", "lottie",
        "lou", "louella", "louie", "louis", "louisa", "louise", "lourdes", "lowell",
        "loyd", "luana", "luann", "luanne", "lucas", "lucia", "luciana", "lucie",
        "lucille", "lucinda", "lucio", "lucius", "lucretia", "lucy", "luigi", "luis",
        "luisa", "lukas", "luke", "lula", "lulu", "luna", "lupe", "luther", "luz",
        "lydia", "lyla", "lyle", "lynda", "lyndon", "lyndsey", "lynette", "lynn",
        "lynne", "lynsey", "mabel", "macy", "madeleine", "madeline", "madelyn",
        "madison", "mae", "magdalena", "maggie", "mai", "malcolm", "malia", "malik",
        "mallory", "mamie", "mandy", "manuel", "manuela", "mara", "marc", "marcela",
        "marcelo", "marcia", "marco", "marcos", "marcus", "margaret", "margarita",
        "margie", "margo", "margot", "marguerite", "maria", "mariah", "marian",
        "mariana", "marianne", "marie", "mariela", "marilyn", "marina", "mario",
        "marion", "marisa", "marisol", "marissa", "marjorie", "mark", "marla",
        "marlene", "marlon", "marsha", "marshall", "marta", "martha", "martin",
        "martina", "marty", "marvin", "mary", "maryann", "mason", "mateo", "mathew",
        "matilda", "matt", "matthew", "matthias", "maude", "maura", "maureen",
        "maurice", "mauricio", "mavis", "max", "maxine", "maxwell", "may", "maya",
        "mayra", "meagan", "megan", "meghan", "mei", "mel", "melanie", "melinda",
        "melisa", "melissa", "melody", "melvin", "mercedes", "meredith", "merle",
        "merrill", "mia", "micah", "michael", "michaela", "micheal", "michele",
        "michelle", "mick", "mickey", "miguel", "mika", "mike", "mikayla", "mildred",
        "miles", "millie", "milton", "mina", "mindy", "minerva", "minnie", "mira",
        "miranda", "miriam", "mitch", "mitchell", "mohamed", "mohammad", "mohammed",
        "moira", "moises", "mona", "monica", "monique", "monroe", "monte", "monty",
        "morgan", "morris", "moses", "muriel", "murphy", "murray", "myra", "myriam",
        "myrna", "myrtle", "nadia", "nadine", "nancy", "nanette", "naomi", "natalia",
        "natalie", "natasha", "nate", "nathan", "nathaniel", "neal", "neil", "nelda",
        "nell", "nellie", "nelson", "nestor", "netta", "nettie", "neva", "newton",
        "nia", "nicholas", "nichole", "nick", "nicola", "nicolas", "nicole", "nicolette",
        "nigel", "nikki", "nina", "noah", "noel", "noelle", "noemi", "nolan", "nona",
        "nora", "norah", "norbert", "noreen", "norma", "norman", "nova", "nuria",
        "octavia", "octavio", "odell", "odessa", "olga", "olive", "oliver", "olivia",
        "ollie", "omar", "opal", "ophelia", "orlando", "orville", "oscar", "osvaldo",
        "otis", "otto", "owen", "pablo", "paige", "paloma", "pam", "pamela", "paola",
        "paolo", "paris", "parker", "pat", "patrice", "patricia", "patrick", "patsy",
        "patti", "patty", "paul", "paula", "paulette", "paulina", "pauline", "pavan",
        "pearl", "pedro", "peggy", "penelope", "penny", "percy", "perry", "pete",
        "peter", "petra", "peyton", "phil", "philip", "phillip", "phoebe", "phyllis",
        "pierre", "pilar", "polly", "porter", "pranav", "preston", "priscilla",
        "priya", "quentin", "quincy", "quinn", "rachael", "rachel", "rachelle", "rae",
        "rafael", "rahul", "raj", "rajesh", "rakesh", "ralph", "rami", "ramiro",
        "ramon", "ramona", "randal", "randall", "randi", "randolph", "randy",
        "raphael", "raquel", "rashad", "raul", "raven", "ravi", "ray", "raymond",
        "raymundo", "reba", "rebecca", "rebekah", "reed", "reese", "reggie", "regina",
        "reginald", "reid", "reilly", "reina", "rena", "renae", "renata", "rene",
        "renee", "reuben", "rex", "reyna", "reynaldo", "rhett", "rhoda", "rhonda",
        "ria", "ricardo", "rich", "richard", "richelle", "rick", "rickey", "rickie",
        "ricky", "rico", "riley", "rita", "river", "rob", "robbie", "robby", "robert",
        "roberta", "roberto", "robin", "robyn", "rocco", "rochelle", "rod", "roderick",
        "rodger", "rodney", "rodolfo", "rodrigo", "rogelio", "roger", "rohan",
        "roland", "rolando", "roman", "romeo", "ron", "ronald", "ronnie", "rory",
        "rosa", "rosalia", "rosalie", "rosalind", "rosalinda", "rosalyn", "rosanna",
        "rosario", "roscoe", "rose", "roseann", "rosemarie", "rosemary", "rosie",
        "roslyn", "ross", "rowan", "roxana", "roxanne", "roxie", "roy", "royce",
        "ruben", "ruby", "rudolf", "rudolph", "rudy", "rufus", "russ", "russell",
        "rusty", "ruth", "ruthie", "ryan", "ryder", "sabrina", "sadie", "sage", "sal",
        "sally", "salma", "salvador", "salvatore", "sam", "samantha", "sami", "samir",
        "sammy", "samuel", "sandra", "sandy", "sanford", "sanjay", "santiago",
        "santos", "sara", "sarah", "sasha", "saul", "savannah", "sawyer", "scott",
        "sean", "sebastian", "selena", "selina", "selma", "serena", "sergio", "seth",
        "shana", "shane", "shanna", "shannon", "shari", "sharon", "shaun", "shauna",
        "shawn", "shawna", "shay", "shayla", "shayna", "sheena", "sheila", "shelby",
        "sheldon", "shelley", "shelly", "shelton", "sheree", "sheri", "sherri",
        "sherrie", "sherry", "sheryl", "shilpa", "shirley", "shonda", "sibyl", "sid",
        "sidney", "sienna", "sierra", "silas", "silvia", "simon", "simona", "simone",
        "skylar", "skyler", "sloane", "sofia", "sol", "soledad", "solomon", "sonia",
        "sonja", "sonny", "sonya", "sophia", "sophie", "spencer", "stacey", "staci",
        "stacie", "stacy", "stan", "stanley", "stefan", "stefanie", "stella",
        "stephan", "stephanie", "stephen", "sterling", "steve", "steven", "stevie",
        "stewart", "stuart", "sue", "summer", "susan", "susana", "susanna", "susanne",
        "susie", "suzanne", "suzette", "suzy", "sybil", "sydney", "sylvester",
        "sylvia", "sylvie", "tabatha", "tabitha", "talia", "tamara", "tami", "tamika",
        "tammi", "tammie", "tammy", "tania", "tanner", "tanya", "tara", "tariq",
        "tasha", "tate", "tatum", "taylor", "teagan", "ted", "teddy", "terence",
        "teresa", "teri", "terrance", "terrell", "terrence", "terri", "terrie",
        "terry", "tess", "tessa", "thad", "thaddeus", "thane", "thea", "thelma",
        "theodore", "theresa", "therese", "thomas", "tia", "tiana", "tiara", "tiffany",
        "tim", "timmy", "timothy", "tina", "tisha", "tito", "tobias", "toby", "todd",
        "tom", "tomas", "tommie", "tommy", "toni", "tonia", "tony", "tonya", "tori",
        "torrey", "tory", "tracey", "traci", "tracie", "tracy", "travis", "trent",
        "trenton", "trevor", "trey", "tricia", "trina", "trisha", "tristan", "troy",
        "trudy", "tucker", "ty", "tyler", "tyra", "tyrell", "tyrone", "tyson",
        "ulysses", "uma", "ursula", "val", "valeria", "valerie", "van", "vance",
        "vanessa", "varun", "vaughn", "velma", "vera", "verna", "vernon", "veronica",
        "vic", "vicki", "vickie", "vicky", "victor", "victoria", "vida", "vikram",
        "vikki", "vince", "vincent", "viola", "violet", "violeta", "virgil",
        "virginia", "vivian", "vivien", "vivienne", "wade", "waldo", "walker",
        "wallace", "wally", "walt", "walter", "wanda", "ward", "warren", "wayne",
        "wei", "wendell", "wendi", "wendy", "werner", "wes", "wesley", "weston",
        "whitney", "wilbert", "wilbur", "wilfred", "wilfredo", "will", "willa",
        "willard", "william", "willie", "willis", "wilma", "wilson", "winifred",
        "winnie", "winston", "woodrow", "wyatt", "wynn", "xavier", "xenia", "yasmin",
        "yasmine", "yates", "yessenia", "yolanda", "yosef", "yuri", "yvette",
        "yvonne", "zach", "zachariah", "zachary", "zack", "zaira", "zane", "zara",
        "zeke", "zoe", "zoey",
    }
)

FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
        "her", "his", "i", "in", "is", "it", "its", "may", "my", "nor", "of", "on",
        "or", "our", "shall", "should", "that", "the", "their", "these", "they",
        "this", "those", "to", "was", "we", "were", "will", "with", "would", "you",
        "your",
    }
)

NON_SURNAME: frozenset[str] = frozenset(
    {
        "academy", "accountability", "accountants", "accounting", "adventures",
        "advisors", "advisory", "agency", "alliance", "apartments", "associates",
        "association", "associations", "authority", "banking", "bay", "beach",
        "booking", "bookings", "branch", "brokerage", "brokers", "bureau", "business",
        "cabins", "canyon", "capital", "catering", "center", "centre", "century",
        "chapel", "chapter", "charity", "cities", "city", "cleaning", "clinic",
        "club", "college", "commercial", "commission", "communities", "community",
        "company", "condos", "construction", "consultants", "consultation",
        "consulting", "contact", "cooling", "corp", "corporation", "cottage",
        "cottages", "council", "county", "creek", "custom", "customer", "customers",
        "demo", "dental", "department", "direct", "district", "electric", "electrical",
        "energy", "enterprise", "enterprises", "equipment", "escrow", "estate",
        "estates", "events", "example", "excursions", "express", "fabrication",
        "facilities", "facility", "federation", "festival", "financial", "fitness",
        "fleet", "floorplan", "floorplans", "foundation", "free", "freight", "fund",
        "funds", "gallery", "gazette", "global", "group", "guest", "guests", "gym",
        "harbor", "harbour", "health", "healthcare", "heating", "heights", "herald",
        "hills", "holdings", "holiday", "hospital", "hotel", "hvac", "inc",
        "industrial", "industries", "industry", "inn", "institute", "insurance",
        "investment", "investments", "island", "isles", "journal", "lake", "lakes",
        "landscaping", "leadership", "league", "legal", "lending", "library", "llc",
        "local", "lodge", "logistics", "lower", "ltd", "machining", "magazine",
        "maintenance", "management", "managing", "manufacturing", "mechanical",
        "media", "medical", "metal", "metro", "mortgage", "motel", "mount", "moving",
        "mt", "museum", "national", "new", "news", "nonprofit", "now", "office",
        "old", "operations", "owner", "owners", "partner", "partners", "place",
        "placeholder", "plaza", "plumbing", "podcast", "port", "precision", "premier",
        "press", "properties", "property", "quality", "radio", "real", "realtors",
        "realty", "regional", "remodeling", "rental", "rentals", "repair", "repairs",
        "resort", "resorts", "review", "reviews", "river", "roofing", "saint", "salon",
        "sample", "schedule", "school", "service", "services", "shores", "society",
        "solutions", "spa", "springs", "st", "staff", "stay", "stays", "storage",
        "studio", "suites", "supplies", "supply", "support", "systems", "team",
        "template", "terrace", "testimonial", "testimonials", "theater", "theatre",
        "times", "title", "today", "tools", "tourism", "town", "transport",
        "transportation", "travel", "tribune", "trust", "union", "university",
        "upper", "vacation", "valley", "vetted", "vetting", "village", "villas",
        "warehouse", "wealth", "weddings", "yoga",
    }
)

TITLE_WORDS: frozenset[str] = frozenset(
    {
        "administrator", "admin", "analyst", "assistant", "associate", "billing",
        "bookkeeper", "ceo", "cfo", "chair", "chairman", "chairperson", "chief",
        "cio", "clerk", "coo", "coordinator", "controller", "cto", "desk", "director",
        "dispatcher", "engineer", "exec", "executive", "finance", "founder", "front",
        "general", "gm", "head", "hr", "intake", "lead", "leader", "leadership",
        "manager", "managing", "marketing", "member", "officer", "operations", "ops",
        "owner", "partner", "president", "principal", "proprietor", "receptionist",
        "representative", "sales", "scheduler", "specialist", "staff", "supervisor",
        "support", "svp", "technician", "vp", "vice",
    }
)

AMBIGUOUS_LEAD: frozenset[str] = frozenset(
    {
        "baker", "basil", "carter", "casey", "chase", "chelsea", "clay", "cooper",
        "fisher", "geneva", "hunter", "jade", "jordan", "mason", "morgan", "parker",
        "porter", "river", "rose", "sawyer", "summer", "taylor", "tucker", "walker",
    }
)

SECOND_BAD: frozenset[str] = NON_SURNAME | TITLE_WORDS | frozenset(
    {
        "agent", "bank", "broker", "church", "dance", "designer", "developer",
        "home", "homes", "land", "law", "realtor", "strategist",
    }
)

_NAME_PREFIXES: frozenset[str] = frozenset({"dr", "mr", "mrs", "ms", "prof"})
_NAME_SUFFIXES: frozenset[str] = frozenset(
    {"jr", "sr", "ii", "iii", "iv", "phd", "md", "cpa", "pe", "mba", "esq"}
)
_BAD_CHARS = set('0123456789@/\\<>[]{}()"|\u00b7\u00bb#*_=+')

_PRAISE_SECTION_RE = re.compile(
    r"\b(?:testimonials?|client\s+reviews?|customer\s+reviews?|what\s+our\s+(?:clients?|customers?)"
    r"\s+say|verified\s+reviews?|client\s+stories|customer\s+feedback|reviews?)\b",
    re.IGNORECASE,
)

_PRAISE_PHRASE_RE = re.compile(
    r"(?:highly\s+recommend|would\s+recommend|best\s+decision|game\s+changer|"
    r"exceeded\s+(?:our\s+)?expectations?|couldn'?t\s+be\s+happier|saved\s+us|"
    r"helped\s+our\s+(?:team|facility|plant|business|company)|working\s+with\s+them|"
    r"pleasure\s+working\s+with|switched\s+to|since\s+we\s+started\s+using|"
    r"we\s+hired\b|they\s+(?:installed|delivered|repaired|built|saved|transformed)|"
    r"their\s+team\s+(?:did|was|is|delivered)|amazing\s+service|fantastic\s+team|"
    r"wonderful\s+job|grateful\s+for|thank\s+you\s+for|5-?star|five\s+stars?|\u2605|"
    r"verified\s+(?:buyer|customer|client|review)|happy\s+customer|satisfied\s+client|"
    r"customer\s+since|client\s+since|wrote\s+a\s+review|posted\s+a\s+review)",
    re.IGNORECASE,
)

_DEMO_URL_RE = re.compile(
    r"/(?:demo|sample-team|sample-roster|template|templates|theme-demo|placeholder|lorem)(?:/|$)",
    re.IGNORECASE,
)

_DEMO_TEXT_RE = re.compile(
    r"(?:lorem\s+ipsum|dolor\s+sit\s+amet|consectetur\s+adipiscing|"
    r"\b(?:john|jane)\s+doe\b|placeholder\s+(?:bio|text|name)|"
    r"insert\s+bio\s+here|your\s+name\s+here|team\s+member\s+name|"
    r"click\s+to\s+edit|sample\s+title|theme\s+demo|sample\s+roster|"
    r"this\s+is\s+a\s+demo)",
    re.IGNORECASE,
)

_FRONT_DESK_RE = re.compile(
    r"\b(?:receptionist|front\s+desk|front\s+office|office\s+assistant|"
    r"administrative\s+assistant|admin\s+assistant|customer\s+service|"
    r"dispatcher|scheduler|intake\s+coordinator|call\s+center|"
    r"billing\s+clerk|accounts\s+payable\s+clerk|support\s+desk|"
    r"general\s+inquiries)\b",
    re.IGNORECASE,
)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+)(.+?)\s*$")
_BOLD_LINE_RE = re.compile(r"^\s*\*\*([^*]{3,70})\*\*\s*$")
_DELIM_RE = re.compile(r"^(.+?)\s*(?:\||—|–|\s-\s)\s*(.+)$")
_TITLE_COLON_NAME_RE = re.compile(
    r"^([A-Za-z][A-Za-z\s/&.-]{1,45}):\s+([A-Z][A-Za-z'-]+(?:\s+[A-Z][A-Za-z'-]+){1,2})$"
)
_COMMA_PAIR_RE = re.compile(r"^([A-Z][A-Za-z'-]+(?:\s+[A-Z][A-Za-z'-]+){1,2}),\s+(.+)$")
_LEADING_BULLET_RE = re.compile(r"^[\s>*•-]+")
_WS_RE = re.compile(r"\s+")
_SURNAME_SHAPE_RE = re.compile(r"^[A-Za-z][A-Za-z\-']+$")
_HYPHEN_APOS_RE = re.compile(r"[-']")
_QUOTE_PRAISE_RE = re.compile(
    r"\b(?:recommend|saved|amazing|great|best|helped|thank|love|impressed|client|customer)\b",
    re.IGNORECASE,
)
_PROSE_NAME_RE = re.compile(
    r"\b([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?(?:\s+[A-Z][a-z]+)?)\b"
)


@dataclass(frozen=True)
class ExtractedPerson:
    """Decision-maker extracted from a first-party or corroborated web page."""

    full_name: str
    title: str
    source_url: str
    evidence_excerpt: str
    confidence: float = 0.85


def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def _clean_markdown_line(line: str) -> str:
    cleaned = _MD_LINK_RE.sub(r"\1", line)
    cleaned = _LEADING_BULLET_RE.sub("", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    return _WS_RE.sub(" ", cleaned).strip()


def _parse_name_tokens(raw: str) -> tuple[list[str], str]:
    normalized = _WS_RE.sub(" ", _strip_accents(raw or "")).strip()
    if not normalized or len(normalized) > 60:
        return [], "empty_or_too_long"
    if any(ch in _BAD_CHARS for ch in normalized):
        return [], "bad_characters"
    if normalized.endswith((".", "!", "?", ":")):
        # Allow known suffixes like "Jr." or "Sr." before rejecting trailing periods.
        tail = normalized.rstrip(".").split()[-1].lower()
        if tail not in _NAME_SUFFIXES:
            return [], "sentence_punctuation"

    raw_tokens = [tok.strip(".,;:-\u2013\u2014") for tok in normalized.split()]
    tokens = [tok for tok in raw_tokens if tok]
    if tokens and tokens[0].lower() in _NAME_PREFIXES:
        tokens = tokens[1:]
    while tokens and tokens[-1].lower() in _NAME_SUFFIXES:
        tokens = tokens[:-1]

    if not (2 <= len(tokens) <= 3):
        return [], "invalid_token_count"

    for tok in tokens:
        if not tok or not tok[0].isalpha():
            return [], "non_alpha_token"
        if not all(ch.isalpha() or ch in "-'" for ch in tok):
            return [], "invalid_token_chars"
    return tokens, "ok"


def is_plausible_person_name(name: str, structured_pipe: bool = False) -> tuple[bool, str]:
    """Validate whether a candidate string is a plausible personal name."""
    tokens, reason = _parse_name_tokens(name)
    if not tokens:
        return False, reason

    low = [tok.lower() for tok in tokens]
    if any(tok in FUNCTION_WORDS for tok in low):
        return False, "function_word"
    if any(tok in TITLE_WORDS for tok in low):
        return False, "title_or_role_word"
    if any(tok in NON_SURNAME for tok in low):
        return False, "org_or_place_word"
    if any(tok.isupper() and len(tok) > 1 for tok in tokens[1:]):
        return False, "shouting_or_acronym"
    if any(tok in SECOND_BAD for tok in low[1:]):
        return False, "business_or_role_surname"
    if low[0] in AMBIGUOUS_LEAD and any(tok in SECOND_BAD for tok in low[1:]):
        return False, "ambiguous_lead_with_business_word"
    if not _SURNAME_SHAPE_RE.match(tokens[1]):
        return False, "invalid_surname_shape"

    base0 = _HYPHEN_APOS_RE.split(low[0])[0]
    if low[0] in GIVEN_NAMES or base0 in GIVEN_NAMES:
        return True, "ok"

    if structured_pipe:
        title_cased = all(
            len(tok) >= 2 and tok[0].isupper() and any(ch.islower() for ch in tok[1:])
            for tok in tokens
        )
        if title_cased:
            return True, "ok_structured"
        return False, "unstructured_non_title_case"

    return False, "unknown_given_name"


def is_praise_or_testimonial_context(context: str) -> bool:
    """Return True when surrounding text is a customer testimonial or praise quote."""
    text = context or ""
    if not text.strip():
        return False
    if _PRAISE_SECTION_RE.search(text):
        return True
    if _PRAISE_PHRASE_RE.search(text):
        return True
    has_quotes = any(q in text for q in ('"', "\u201c", "\u201d"))
    if has_quotes and _QUOTE_PRAISE_RE.search(text):
        return True
    return False


def is_demo_roster_page(url: str, text: str) -> bool:
    """Return True when a URL or text indicates a placeholder or template team roster."""
    if _DEMO_URL_RE.search(url or ""):
        return True
    body = text or ""
    if _DEMO_TEXT_RE.search(body):
        return True
    low = body.lower()
    if "john smith" in low and "jane smith" in low:
        return True
    return False


def _compile_title_patterns(titles: Sequence[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for title in titles:
        cleaned = " ".join(title.strip().split())
        if not cleaned:
            continue
        pattern = re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE)
        compiled.append((cleaned, pattern))
    return compiled


def _match_decision_maker_title(
    text: str,
    patterns: list[tuple[str, re.Pattern[str]]],
) -> str | None:
    for _, pat in patterns:
        if pat.search(text):
            return " ".join(text.strip().split())
    return None


def _extract_title_phrase(
    text: str,
    patterns: list[tuple[str, re.Pattern[str]]],
) -> str | None:
    for canonical, pat in patterns:
        match = pat.search(text)
        if match:
            return match.group(0) or canonical
    return None


def _extract_prose_candidates(
    line: str,
    patterns: list[tuple[str, re.Pattern[str]]],
) -> list[tuple[str, str, bool]]:
    found: list[tuple[str, str, bool]] = []
    for _, pat in patterns:
        for match in pat.finditer(line):
            matched_title = match.group(0)
            window_start = max(0, match.start() - 70)
            window_end = min(len(line), match.end() + 70)
            before = line[window_start : match.start()]
            after = line[match.end() : window_end]
            for fragment in (before, after):
                for name_match in _PROSE_NAME_RE.finditer(fragment):
                    cand_name = name_match.group(1)
                    # Try full 3-word and 2-word slice so leading prose words are not stuck.
                    words = cand_name.split()
                    slices = [cand_name]
                    if len(words) == 3:
                        slices.extend([" ".join(words[:2]), " ".join(words[1:])])
                    for candidate in slices:
                        ok, _ = is_plausible_person_name(candidate, structured_pipe=False)
                        if ok:
                            found.append((candidate, matched_title, False))
                            break
    return found


def extract_people_from_page(
    page: RetainedPage,
    decision_maker_titles: Sequence[str],
    *,
    require_same_page_name_and_title: bool = True,
) -> tuple[list[ExtractedPerson], list[RefusalReceipt]]:
    """Extract decision-makers from a RetainedPage while rejecting praise quotes and demo pages."""
    raw_url = page.final_url or page.requested_url
    try:
        canon_url = canonicalize_url(raw_url)
    except ValueError:
        canon_url = raw_url
    site_id = normalize_domain(canon_url) or canon_url

    if is_demo_roster_page(canon_url, page.markdown):
        return (
            [],
            [
                RefusalReceipt(
                    subject_id=site_id,
                    candidate_value=canon_url,
                    reason="other",
                    detail="Rejected demo or placeholder roster page",
                    source_url=canon_url,
                )
            ],
        )

    title_patterns = _compile_title_patterns(decision_maker_titles)
    lines = page.markdown.splitlines()

    extracted: dict[str, ExtractedPerson] = {}
    refusals: list[RefusalReceipt] = []
    seen_refusals: set[tuple[str, str]] = set()
    front_desk_hits: list[str] = []

    def _add_refusal(receipt: RefusalReceipt) -> None:
        key = (receipt.candidate_value.lower(), receipt.reason)
        if key not in seen_refusals:
            seen_refusals.add(key)
            refusals.append(receipt)

    current_section = ""
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        heading_match = _MD_HEADING_RE.match(raw_line)
        bold_match = _BOLD_LINE_RE.match(raw_line)
        cleaned = _clean_markdown_line(raw_line)

        if not cleaned:
            idx += 1
            continue

        # Local paragraph window (same section, +/- 2 non-empty neighbors).
        start_ctx = max(0, idx - 2)
        end_ctx = min(len(lines), idx + 3)
        block_lines = [lines[j] for j in range(start_ctx, end_ctx)]
        local_context = f"{current_section}\n" + "\n".join(block_lines)

        candidates: list[tuple[str, str, bool, str]] = []

        # Pattern 1: Markdown heading or bold name followed by title on the next non-empty line.
        if heading_match or bold_match:
            head_text = _clean_markdown_line(
                heading_match.group(1) if heading_match else bold_match.group(1)  # type: ignore[union-attr]
            )
            if _PRAISE_SECTION_RE.search(head_text):
                current_section = head_text
                idx += 1
                continue
            ok_head_name, _ = is_plausible_person_name(head_text, structured_pipe=True)
            if ok_head_name:
                next_idx = idx + 1
                while next_idx < len(lines) and not lines[next_idx].strip():
                    next_idx += 1
                if next_idx < len(lines):
                    next_line = _clean_markdown_line(lines[next_idx])
                    if len(next_line) <= 90:
                        candidates.append(
                            (head_text, next_line, True, f"{head_text} | {next_line}")
                        )
            else:
                current_section = head_text

        # Pattern 2: Inline pipe/dash delimiter: "Name | Title" or "Name - Title".
        if "|" in cleaned and not any(q in cleaned for q in ('"', "\u201c", "\u201d")):
            pipe_parts = [part.strip() for part in cleaned.split("|") if part.strip()]
            if len(pipe_parts) >= 2:
                ok_first, _ = is_plausible_person_name(pipe_parts[0], structured_pipe=True)
                ok_second, _ = is_plausible_person_name(pipe_parts[1], structured_pipe=True)
                if ok_first:
                    candidates.append((pipe_parts[0], pipe_parts[1], True, cleaned[:220]))
                elif ok_second:
                    candidates.append((pipe_parts[1], pipe_parts[0], True, cleaned[:220]))
        else:
            delim_match = _DELIM_RE.match(cleaned)
            if delim_match:
                left = delim_match.group(1).strip()
                right = delim_match.group(2).strip()
                # Handle quote attribution like '"Great work!" - Carlos Vega, CEO'.
                if any(q in left for q in ('"', "\u201c", "\u201d")):
                    comma_right = _COMMA_PAIR_RE.match(right)
                    if comma_right:
                        candidates.append(
                            (
                                comma_right.group(1).strip(),
                                comma_right.group(2).strip(),
                                False,
                                cleaned[:220],
                            )
                        )
                    else:
                        candidates.append((right, "", False, cleaned[:220]))
                else:
                    ok_left, _ = is_plausible_person_name(left, structured_pipe=True)
                    ok_right, _ = is_plausible_person_name(right, structured_pipe=True)
                    if ok_left:
                        candidates.append((left, right, True, cleaned[:220]))
                    elif ok_right:
                        candidates.append((right, left, True, cleaned[:220]))

        # Pattern 3: "Title: Name".
        colon_match = _TITLE_COLON_NAME_RE.match(cleaned)
        if colon_match:
            candidates.append(
                (colon_match.group(2).strip(), colon_match.group(1).strip(), True, cleaned[:220])
            )

        # Pattern 4: "Name, Title".
        comma_match = _COMMA_PAIR_RE.match(cleaned)
        if comma_match:
            candidates.append(
                (comma_match.group(1).strip(), comma_match.group(2).strip(), False, cleaned[:220])
            )

        # Pattern 5: Prose token-window around decision-maker title mentions.
        if not candidates:
            for cand_name, cand_title, structured in _extract_prose_candidates(
                cleaned, title_patterns
            ):
                candidates.append((cand_name, cand_title, structured, cleaned[:220]))

        for cand_name, cand_title, is_structured, excerpt in candidates:
            clean_name = " ".join(cand_name.strip().split())
            clean_title = " ".join(cand_title.strip().split())
            praise_hit = is_praise_or_testimonial_context(local_context) or (
                is_praise_or_testimonial_context(cleaned)
            )
            ok_name, _ = is_plausible_person_name(clean_name, structured_pipe=is_structured)
            if not ok_name:
                continue

            if praise_hit:
                _add_refusal(
                    RefusalReceipt(
                        subject_id=site_id,
                        candidate_value=clean_name,
                        reason="praise_quote_not_employment",
                        detail=f"Rejected testimonial or praise quote mentioning {clean_name}",
                        source_url=canon_url,
                    )
                )
                continue

            matched_title = (
                _match_decision_maker_title(clean_title, title_patterns)
                if clean_title
                else None
            )
            if matched_title is None and not require_same_page_name_and_title:
                matched_title = _extract_title_phrase(page.markdown, title_patterns)

            if matched_title is not None:
                # Trim over-long title strings (e.g. "CEO of Northstar" -> keep concise title).
                concise_title = matched_title[:80].strip(" ,;|-")
                conf = 0.90 if is_structured else 0.82
                if page.source_tier == "search_snippet":
                    conf = min(conf, 0.65)
                key = clean_name.lower()
                existing = extracted.get(key)
                if existing is None or conf > existing.confidence:
                    extracted[key] = ExtractedPerson(
                        full_name=clean_name,
                        title=concise_title,
                        source_url=canon_url,
                        evidence_excerpt=excerpt,
                        confidence=conf,
                    )
            elif clean_title and _FRONT_DESK_RE.search(clean_title):
                front_desk_hits.append(f"{clean_name} ({clean_title})")

        idx += 1

    if not extracted and front_desk_hits:
        _add_refusal(
            RefusalReceipt(
                subject_id=site_id,
                candidate_value=front_desk_hits[0],
                reason="front_desk_only",
                detail=(
                    "Only front-desk or administrative staff found; "
                    "no decision-maker title matched"
                ),
                source_url=canon_url,
            )
        )

    return list(extracted.values()), refusals
