package com.example.mediastudio.ui.viewmodel

import android.app.Application
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import coil.Coil
import com.example.mediastudio.data.api.SupabaseCatalogItem
import com.example.mediastudio.data.api.SupabaseRepository
import com.example.mediastudio.data.model.ArchiveMovie
import com.example.mediastudio.data.update.AppUpdateManager
import com.squareup.moshi.Json
import com.squareup.moshi.Moshi
import com.squareup.moshi.Types
import com.squareup.moshi.kotlin.reflect.KotlinJsonAdapterFactory
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import retrofit2.Retrofit
import retrofit2.converter.moshi.MoshiConverterFactory
import retrofit2.http.GET
import retrofit2.http.Query
import kotlin.math.ceil

enum class ContentTab {
    MOVIES, ANIMATION, SERIES, CONCERTS, FAVORITES
}

data class GenreOption(
    val title: String,
    val query: String,
    val defaultSort: String = "downloads desc",
    val isAdultCategory: Boolean = false,
    val isAnimationCategory: Boolean = false,
    val isSeriesCategory: Boolean = false,
    val isConcertCategory: Boolean = false,
    val isAuthorCollection: Boolean = false,
    val isFranchiseCollection: Boolean = false,
    val isTimeMachineCategory: Boolean = false
)

data class RatedMovie(
    val movie: ArchiveMovie,
    val rating: String,
    val relevanceScore: Double = 0.0
)

private data class CatalogSnapshot(
    val sourceItemsRef: List<SupabaseCatalogItem>,
    val deduplicatedAll: List<SupabaseCatalogItem>,
    val adultMovies: List<SupabaseCatalogItem>,
    val liveActionMovies: List<SupabaseCatalogItem>,
    val animatedMoviesAndShorts: List<SupabaseCatalogItem>,
    val liveActionSeries: List<SupabaseCatalogItem>,
    val animatedSeries: List<SupabaseCatalogItem>,
    val concerts: List<SupabaseCatalogItem>
)

private data class ArchiveSearchResponse(val response: ArchiveResponseBody?)
private data class ArchiveResponseBody(
    val numFound: Int?,
    val docs: List<RawArchiveDoc>?
)
private data class RawArchiveDoc(
    val identifier: String?,
    val title: Any?,
    val creator: Any?,
    val description: Any?,
    val collection: Any?,
    val subject: Any? = null,
    val runtime: Any?,
    @Json(name = "item_size") val itemSize: Any? = null,
    val year: Any? = null,
    @Json(name = "avg_rating") val avgRating: Any?,
    @Json(name = "num_reviews") val numReviews: Any?
)

private interface ArchiveSearchApi {
    @GET("advancedsearch.php")
    suspend fun searchMovies(
        @Query("q") query: String,
        @Query("fl[]") fields: List<String> = listOf(
            "identifier", "title", "creator", "description", "collection",
            "subject", "runtime", "item_size", "year", "avg_rating", "num_reviews"
        ),
        @Query("sort[]") sort: String = "downloads desc",
        @Query("rows") rows: Int = 150,
        @Query("page") page: Int = 1,
        @Query("output") output: String = "json"
    ): ArchiveSearchResponse
}

class HomeViewModel(application: Application) : AndroidViewModel(application) {

    private val prefs = application.getSharedPreferences("MediaStudioPrefs", Context.MODE_PRIVATE)

    private val moshi = Moshi.Builder()
        .add(KotlinJsonAdapterFactory())
        .build()

    private val favoritesAdapter = moshi.adapter<List<ArchiveMovie>>(
        Types.newParameterizedType(List::class.java, ArchiveMovie::class.java)
    )

    private val api: ArchiveSearchApi = Retrofit.Builder()
        .baseUrl("https://archive.org/")
        .addConverterFactory(MoshiConverterFactory.create(moshi))
        .build()
        .create(ArchiveSearchApi::class.java)

    private val adultEroticKeywords = listOf(
        "18+", "erotski", "erotic", "erotica", "erotik", "xxx", "porn", "porno",
        "pornography", "adult film", "adult movie", "adultvhs", "softcore", "hardcore",
        "playboy", "penthouse", "orgy", "fetish", "nc-17", "alpha france", "nsfw",
        "vintage porn", "baise moi", "baise-moi", "fick mich", "schulmädchen", "sexfilm",
        "tinto brass", "jess franco", "zalman king", "just jaeckin", "radley metzger",
        "emmanuelle", "caligula", "kaligula", "last tango in paris", "posljednji tango u parizu",
        "9½ weeks", "9 1/2 weeks", "nine 1/2 weeks", "devet i pol tjedana", "showgirls",
        "basic instinct", "sirove strasti", "fifty shades", "pedeset nijansi", "365 days",
        "365 dana", "salò", "belle de jour", "ljepotica dana", "henry & june", "henry i june",
        "realm of the senses", "empire des sens", "carstvo čula", "romance x",
        "anatomy of hell", "anatomija pakla", "jeune & jolie", "young & beautiful",
        "below her mouth", "room in rome", "soba u rimu", "shortbus", "the brown bunny",
        "histoire d'o", "story of o", "lady chatterley", "ai no corrida"
    )

    private val hardcoreXxxKeywords = listOf(
        "xxx", "hardcore", "hard core", "porno", "porn", "pornography", "vintage porn",
        "adultvhs", "adult vhs", "alpha france", "dorcel", "marc dorcel", "private gold",
        "private media", "colmax", "burdigala", "mario salieri", "joe d'amato", "lasse braun",
        "gerard kikoine", "francis leroi", "film x", "vietato ai minori", "vm18",
        "vivid", "hustler video", "hustler magazine", "hustler white", "penthouse", "playboy", "taboo", "deep throat", "insatiable", "satanic sluts", "sexual massage", "pianeta eros",
        "orgy", "fetish", "bdsm", "gangbang", "swinger"
    )

    private val softEroticKeywords = listOf(
        "showgirls", "basic instinct", "sirove strasti", "9½ weeks", "9 1/2 weeks",
        "nine 1/2 weeks", "devet i pol tjedana", "last tango in paris", "posljednji tango",
        "emmanuelle", "emanuela", "caligula", "kaligula", "fifty shades", "pedeset nijansi",
        "365 days", "365 dana", "belle de jour", "ljepotica dana", "salò",
        "henry & june", "henry i june", "realm of the senses", "carstvo čula",
        "romance x", "anatomy of hell", "jeune & jolie", "young & beautiful",
        "below her mouth", "room in rome", "soba u rimu", "shortbus", "the brown bunny",
        "histoire d'o", "story of o", "priča o o", "lady chatterley", "ai no corrida",
        "tinto brass", "zalman king", "just jaeckin", "radley metzger", "jess franco",
        "red shoe diaries", "wild orchid", "divlja orhideja", "body heat", "unfaithful",
        "eyes wide shut", "oči širom zatvorene", "nymphomaniac", "nimfomanka",
        "the dreamers", "sanjari", "bitter moon", "gorki mjesec",
        "poison ivy", "sliver", "color of night", "wild things",
        "flesh gordon", "sins of desire"
    )

    private val adultShortRegexes = adultEroticKeywords
        .filter { it.length <= 5 }
        .map { Regex("\\b${Regex.escape(it)}\\b") }

    private val adultLongKeywords = adultEroticKeywords.filter { it.length > 5 }

    private val blockedSpecificAdultKeywords = listOf(
        "hentai", "ecchi", "yaoi", "yuri", "adult anime", "bara",
        "naked highway", "hustler white", "new york city inferno", "hologram-1993",
        "homoseksual", "homosexual", "all-male", "all male",
        "gay porn", "gay porno", "gay xxx", "gay film", "gay movie", "gay video",
        "gay sex", "gay erotic", "gay men", "gay male", "male gay", "boy love",
        "men on men", "man on man", "twink",
        "bel ami", "corbin fisher", "sean cody", "cockyboys", "lucas entertainment",
        "falcon studios", "titan men", "raging stallion", "kristen bjorn", "cazzo film",
        "kodoku", "frank-moore-archives", "sfartinstitute", "kusf-rampage", "porn of the dead", "blue angel cafe"
    )

    private val blockedMaleGayRegex = Regex(
        "(?i)(?:\\b(?:gay|gays|gej|gejevi|gejeva|homoseksual\\w*|homosexual\\w*|queer|lgbt\\w*|all[\\s._-]*male|" +
            "male[\\s._-]*gay|men[\\s._-]*on[\\s._-]*men|man[\\s._-]*on[\\s._-]*man|boy[\\s._-]*love|yaoi|bara|" +
            "twinks?|bareback\\w*|naked[\\s._-]*highway|hustler[\\s._-]*white|new[\\s._-]*york[\\s._-]*city[\\s._-]*inferno|hologram[\\s._-]*1993|" +
            "bruce[\\s._-]*labruce|tom[\\s._-]*of[\\s._-]*finland|bel[\\s._-]*ami|corbin[\\s._-]*fisher|" +
            "sean[\\s._-]*cody|men\\.com|cockyboys|lucas[\\s._-]*entertainment|falcon[\\s._-]*studios|" +
            "titan[\\s._-]*men|raging[\\s._-]*stallion|hot[\\s._-]*house|kristen[\\s._-]*bjorn|cazzo[\\s._-]*film)\\b)"
    )

    private val blockedRegionalAndArabicKeywords = listOf(
        "bollywood", "tollywood", "kollywood", "hindi", "telugu", "tamil", "urdu",
        "punjabi", "desi", "bengali", "malayalam", "marathi", "gujarati", "kannada",
        "arabic", "arab", "islam", "quran", "khutba", "dourous", "muslim", "sheikh",
        "indonesian", "indonesia", "malay", "malaysia", "tagalog", "bahasa", "sinetron",
        "dengan", "cinta", "jakarta", "yogyakarta", "bandung", "surabaya"
    )

    private val blockedUnicodeScriptRegex = Regex("[\\u0600-\\u06FF\\u0750-\\u077F\\u0900-\\u0D7F]")
    private val blockedRegionalWordRegex = Regex(
        "\\b(${blockedRegionalAndArabicKeywords.joinToString("|") { Regex.escape(it) }})\\b"
    )
    private val mainstreamStudioOrLangRegex = Regex(
        "(?i)\\b(hollywood|warner|universal|paramount|columbia|sony|20th\\s+century|disney|pixar|mgm|lionsgate|new\\s+line|miramax|a24|bbc|itv|hbo|netflix|canal\\+|gaumont|pathe|studio\\s+canal|tf1|zdf|ard|rai|cinecitta|medusa|atresmedia|rtve|telecinco|uk|usa|american|british|french|italian|german|spanish|eng|english|spa|fre|fra|ita|ger|deu)\\b"
    )
    private val nonMainstreamRegionalRegex = Regex(
        "(?i)(?:\\b(?:japanese|jap|jpn|korean|kor|chinese|chi|mandarin|cantonese|greek|gre|ell|turkish|tur|thai|tha|vietnamese|vie|russian|rus|polish|pol|hungarian|hun|czech|ces|romanian|ron|toho|toei|shochiku|kadokawa|daiei|nikkatsu|twn|hkg|chn|tokusatsu|kamen\\s+rider|ultraman|super\\s+sentai|gundam|doraemon)\\b|[\\u3040-\\u30FF\\u4E00-\\u9FFF\\uAC00-\\uD7AF\\u0370-\\u03FF\\u0400-\\u04FF])"
    )
    private val nonLatinTitleRegex = Regex("[\\u0400-\\u04FF\\u0370-\\u03FF\\u0600-\\u06FF\\u0900-\\u0D7F\\u3040-\\u30FF\\u4E00-\\u9FFF\\uAC00-\\uD7AF]")
    private val yearParenRegex = Regex("\\(\\d{4}\\)")
    private val nonAlnumTitleRegex = Regex("[^a-z0-9čćžšđ]")
    private val nonSearchCharRegex = Regex("[^a-z0-9čćžšđ\\s]")
    private val multiSpaceRegex = Regex("\\s+")
    private val seriesIndicatorRegex = Regex("(?i)\\b(s\\d{1,2}e\\d{1,2}|season\\s*\\d+|episode\\s*\\d+|\\d+x\\d+|tv\\s*series)\\b")
    private val numericCleanRegex = Regex("[^0-9.]")

    private val hdWidescreenQualityRegex = Regex(
        "(?i)\\b(1080p|2160p|4k|720p|bluray|blu-ray|bdrip|brrip|web-dl|webdl|webrip|widescreen|16x9|16_9|16-9|remastered|restored)\\b"
    )
    private val lowVhsQualityRegex = Regex(
        "(?i)\\b(vhs|vhdrip|laserdisc|ldrip|fullscreen|full[\\s._-]*screen|4x3|4_3|4-3|480p|360p|240p|camrip|telesync|telecine|dvdscr)\\b"
    )

    private val blockedSearchNoiseKeywords = listOf(
        "all 6", "movies 1 -", "movies 1-", "n64", "ps1", "ps2", "snes", "nes",
        "gameplay", "longplay", "walkthrough", "speedrun", "soundtrack", "audiobook",
        "radio drama", "fan film", "fan-film", "trailer", "teaser", "tv spot",
        "movie_trailers", "sneak peek", "featurette", "screen test", "test footage",
        "gag reel", "blooper", "unboxing", "reaction", "commercial", "promo"
    )

    private val shortCartoonNoiseRegex = Regex(
        "(?i)(?:friday\\s+night\\s+funkin|zagrajmy|let'?s\\s*play|playthrough|walkthrough|longplay|" +
            "speedrun|retromat|funny\\s+cartoon\\s+for\\s+kids|cartoon\\s+love\\s+story|" +
            "sings\\s+goofy\\s+goober|animation\\s+breakdowns?|secret\\s+galaxy|the\\s+history\\s+of\\s+chip|" +
            "discovery\\s+education|cut\\s+sequence\\s+from|music\\s+and\\s+effects|minecraft|roblox|gacha\\s+life)"
    )

    private val animationKeywords = listOf(
        "animirani", "crtani", "crtić", "cartoon", "animation", "anime", "pixar", "disney",
        "looney tunes", "tom and jerry", "bugs bunny", "popeye", "ghibli", "chihiro",
        "koralina", "coraline", "angry birds", "mačak u čizmama", "puss in boots",
        "evangelion", "wolfwalkers", "klaus", "bojack", "phineas", "gumball", "dr.stone",
        "batman: crtana", "animated series", "south park", "simpsons",
        "profesor baltazar", "professor balthazar", "šegrt hlapić", "čudesna šuma", "čarobnjakov šešir", "surogat"
    )

    private val animGenresSet = setOf(
        "animirani klasici",
        "disney i pixar klasici",
        "disney kratki crtići",
        "animirani filmovi",
        "klasični crtići",
        "animirane serije",
        "ex-yu crtići"
    )

    private val disneyPixarKeywords = listOf(
        "disney", "pixar", "walt disney", "mickey mouse", "donald duck", "goofy",
        "pluto", "silly symphon", "steamboat willie", "oswald", "chip 'n' dale", "chip and dale",
        "toy story", "priča o igračkama", "finding nemo", "potraga za nemom",
        "finding dory", "potraga za dorom", "lion king", "kralj lavova",
        "frozen", "snježno kraljevstvo", "aladdin", "aladin",
        "the incredibles", "incredibles", "izbavitelji",
        "cars", "auti", "monsters, inc", "monsters inc", "monsters university",
        "čudovišta iz ormara", "čudovišta sa sveučilišta",
        "up (", "nebesa", "wall-e", "wall·e", "coco", "coco i velika tajna",
        "soul", "duša", "luca", "turning red", "crvena panda",
        "inside out", "izvrnuto obrnuto", "brave", "hrabra merida",
        "a bug's life", "život buba", "ratatouille", "juhu-hu",
        "onward", "naprijed", "lightyear", "elemental", "elementi",
        "beauty and the beast", "ljepotica i zvijer", "little mermaid", "mala sirena",
        "cinderella", "pepeljuga", "snow white", "snjeguljica",
        "pinocchio", "pinokio", "dumbo", "bambi", "peter pan", "petar pan",
        "jungle book", "knjiga o džungli", "101 dalmatians", "101 dalmatinac",
        "aristocats", "mačke iz visokog društva", "robin hood",
        "mulan", "tarzan", "hercules", "herkul", "pocahontas",
        "hunchback of notre dame", "zvonar crkve notre dame",
        "tangled", "vrlo zapetljana priča", "moana", "vaiana",
        "zootopia", "zootropola", "encanto", "big hero 6", "ekipa za 6",
        "wreck-it ralph", "krš i lom", "lilo & stitch", "lilo i stitch",
        "treasure planet", "planet s blagom", "atlantis", "atlantida",
        "emperor's new groove", "careva nova ćud", "kronk", "tigger",
        "winnie the pooh", "medvjedić winnie", "mickey's", "miki, paško"
    )

    private val exYuGenreNames = setOf(
        "ex-yu filmovi",
        "ex-yu klasici",
        "ex-yu crtići",
        "ex-yu animirani",
        "ex-yu serije"
    )

    private val exYuKeywords = listOf(
        "ex-yu", "ex yu", "zagreb film", "jadran film", "avala film", "centar film",
        "sutjeska film", "bosna film", "vardar film", "viba film", "zeta film",
        "kosovo film", "croatia film", "domaci film", "domaći film", "jugoslavija", "yugoslavia",
        "ko to tamo peva", "maratonci trče", "maratonci trce", "balkanski špijun", "tko pjeva zlo ne misli",
        "vlak u snijegu", "družba pere kvržice", "bitka na neretvi", "sutjeska (1973",
        "valter brani sarajevo", "walter brani sarajevo", "kozara (1962", "kapetan leši",
        "gosti iz galaksije", "gruntovčani", "malo misto", "velo misto",
        "smogovci", "bolji život", "vruć vetar", "kamiondžije",
        "dom za vešanje", "dom za vješanje", "crna mačka, beli mačor", "crna macka beli macor",
        "otac na službenom putu", "sjećaš li se dolly bell", "variola vera",
        "lepa sela lepo gore", "mi nismo anđeli", "bure baruta",
        "sabirni centar", "nacionalna klasa", "varljivo leto", "davitelj protiv davitelja",
        "specijalno vaspitanje", "majstori, majstori", "kuduz", "ničija zemlja",
        "quo vadis, aida", "banović strahinja", "kiklop (1982", "sokol ga nije volio",
        "ne okreći se sine", "dečak iz vode", "dečko koji obećava",
        "kad budem mrtav i beo", "skupljači perja", "w.r. misterije organizma",
        "čovjek nije tica", "ljubavni slučaj", "petrijin venac",
        "miris poljskog cveća", "čudo neviđeno", "lepota poroka", "u ime naroda",
        "žikina dinastija", "lude godine", "tesna koža", "hajde da se volimo",
        "laf u srcu", "radovan iii", "radovan treći", "balkanska pravila",
        "munje!", "kad porastem biću kengur", "mrtav 'ladan", "zona zamfirova",
        "ivkova slava", "montevideo, bog te video", "vidimo se u montevideu", "južni vetar", "karaula",
        "metastaze", "ljudožder vegetarijanac", "fine mrtve djevojke", "kako je počeo rat na mom otoku",
        "šuma summarum", "svećenikova djeca", "osmi povjerenik",
        "dnevnik diane budisavljević", "tereza37", "glembajevi", "u raljama života",
        "samo jednom se ljubi", "okupacija u 26 slika", "pad italije", "večernja zvona",
        "ritam zločina", "povratak otpisanih", "otpisani (1974", "izbavitelj (1976",
        "maršal", "grbavica", "leptirica", "kekec", "deveti krug",
        "murina", "dara iz jasenovca", "zimovanje u jakobsfeldu", "kako sam sistematski uništen",
        "prije kiše", "četverored", "sonja i bik", "nevjeste dolaze", "neka čudna zemlja",
        "oslobođenje skoplja", "punk nije mrtav", "štićenik", "elegija lovora", "yumex"
    )

    private val nonExYuFalsePositivesRegex = Regex(
        "(?i)(?:odred\\s+otpisanih|suicide\\s+squad|kralj\\s+arthur|king\\s+arthur|\\banna\\s*\\(|vrisak\\s*2|scream\\s*2|red\\s+tails|\\blockout\\b|iza\\s+neprijateljskih\\s+linija|behind\\s+enemy\\s+lines|fritz\\s+lang|\\bm\\s*-\\s*potraga|\\bm\\s*\\(1931\\)|underworld|august\\s+underground|underground:\\s*the\\s+julian|dirty\\s+dozen|american\\s+scumbags|tempi\\s+di\\s+guerra|visions\\s+of\\s+europe|graveyard\\s+shift|i\\s+brod\\s+dalje\\s+plovi|transylvania\\s+6-5000|zlato\\s+za\\s+odvažne|kelly'?s\\s+heroes|tin\\s+drum|limeni\\s+bubanj|mrtvi\\s+su\\s+živi|avenger|leon\\s+profesionalac|l[eé]on:?\\s+the\\s+professional|pod\\s+zelenim\\s+zastavama|under\\s+ten\\s+flags)"
    )

    private val exYuExactWordRegex = Regex(
        "(?i)(?:^profesionalac\\b|^izbavitelj\\b|^povratak\\s+otpisanih\\b|^otpisani\\b(?!\\s*:)|^underground\\b|^podzemlje\\b|^rane\\b|^klip\\b|^1\\s+na\\s+1\\b|^dan\\s+više\\b|^zradirani\\b)"
    )

    private val christmasFamilyRegex = Regex(
        "(?i)(?:\\b(?:božić|bozic|božićn[aieou]?|bozicn[aieou]?|christmas|xmas|santa\\s+claus|santa\\s+clause|santa\\s+buddies|santa\\s+paws|djed\\s+mraz|djed\\s+božićnjak|grinch|sam\\s+u\\s+kući|home\\s+alone|polar\\s+express|polarni\\s+ekspres|jingle\\s+all\\s+the\\s+way|luda\\s+božićna\\s+zvona|miracle\\s+on\\s+34th|čudo\\s+u\\s+34|elf\\s*\\(|vilenjak\\s*\\(|christmas\\s+carol|božićna\\s+priča|it'?s\\s+a\\s+wonderful\\s+life|divan\\s+život|scrooge|scrooged|the\\s+holiday|ljubav\\s+i\\s+praznici|love\\s+actually|zapravo\\s+ljubav|white\\s+christmas|bijeli\\s+božić|holiday\\s+inn|klaus\\s*\\(|arthur\\s+christmas|arthur\\s+božić|muppet\\s+christmas|muppeti\\s*-\\s*božićna|charlie\\s+brown\\s+christmas|rudolph|frosty\\s+the\\s+snowman|legend\\s+of\\s+frosty|jack\\s+frost|deck\\s+the\\s+halls|four\\s+christmases|četiri\\s+božića|noelle|fred\\s+claus|national\\s+lampoon'?s\\s+christmas|najluđi\\s+božić|prancer|nutcracker|orašar|predbožićna\\s+noćna\\s+mora|nightmare\\s+before\\s+christmas)\\b)"
    )

    // Isključivo dugometražni Ex-Yu animirani filmovi (kratkometražni serijali poput Baltazara/Medvjedića/Cipelića idu u Animirane serije)
    private val exYuFeatureAnimatedKeywords = listOf(
        "čudesna šuma", "cudesna suma",
        "čarobnjakov šešir", "carobnjakov sesir",
        "čudnovate zgode šegrta hlapića", "šegrt hlapić", "segrt hlapic",
        "cvrčak i mravica", "cvrcak i mravica"
    )

    private val iconicConcertArtists = listOf(
        "queen", "pink floyd", "led zeppelin", "metallica", "ac/dc", "acdc", "iron maiden",
        "nirvana", "guns n' roses", "guns n roses", "u2", "rolling stones", "beatles",
        "david bowie", "michael jackson", "madonna", "prince", "elton john", "eric clapton",
        "dire straits", "depeche mode", "coldplay", "radiohead", "pearl jam",
        "red hot chili peppers", "foo fighters", "black sabbath", "deep purple",
        "bob marley", "bob dylan", "bruce springsteen", "the who", "jimi hendrix",
        "doors", "eagles", "fleetwood mac", "phil collins", "genesis", "sting", "police",
        "bon jovi", "aerosmith", "van halen", "kiss", "judas priest", "slayer", "megadeth",
        "pantera", "rammstein", "system of a down", "linkin park", "rage against the machine",
        "green day", "oasis", "blur", "cure", "smiths", "rem", "r.e.m.", "talking heads",
        "frank sinatra", "elvis presley", "whitney houston", "celine dion", "adele",
        "beyonce", "beyoncé", "taylor swift", "lady gaga", "robbie williams", "george michael",
        "tina turner", "stevie wonder", "ray charles", "aretha franklin", "james brown",
        "pavarotti", "luciano pavarotti", "three tenors", "andrea bocelli", "andre rieu",
        "andré rieu", "philharmonic", "symphony", "berliner philharmoniker", "wiener philharmoniker",
        "miles davis", "john coltrane", "louis armstrong", "ella fitzgerald", "b.b. king", "bb king"
    )

    private val officialConcertMarkersRegex = Regex(
        "(?i)\\b(official|dvd|blu-?ray|bdrip|brrip|remastered|restored|1080p|720p|4k|2160p|" +
            "unplugged|mtv\\s+unplugged|live\\s+aid|woodstock|wembley|madison\\s+square\\s+garden|" +
            "royal\\s+albert\\s+hall|red\\s+rocks|montreux|glastonbury|rock\\s+in\\s+rio|" +
            "live\\s+at\\s+pompeii|live\\s+at\\s+budokan|live\\s+at\\s+the\\s+apollo|pulse|delicate\\s+sound)\\b"
    )

    private val bootlegConcertPenaltyRegex = Regex(
        "(?i)\\b(bootleg|audience|fancam|fan\\s*cam|camrip|handheld|taper|aud\\d*|rehearsal|" +
            "soundcheck|karaoke|tribute|cover\\s+band|audio\\s+only|interview|behind\\s+the\\s+scenes)\\b"
    )

    val exactAuthorOrder = listOf(
        "Martin Scorsese", "Steven Spielberg", "Quentin Tarantino", "Stanley Kubrick",
        "Christopher Nolan", "Ridley Scott", "James Cameron", "Peter Jackson",
        "George Lucas", "Tim Burton", "David Fincher", "Robert Zemeckis",
        "Guillermo del Toro", "Wes Anderson", "Spike Lee", "Jerry Bruckheimer",
        "Russo braća", "Alfred Hitchcock", "Francis Ford Coppola", "Woody Allen",
        "Brian De Palma", "Sergio Leone", "David Lynch", "Braća Coen",
        "Pedro Almodóvar", "Paul Thomas Anderson", "Denis Villeneuve", "Michael Haneke",
        "Lars von Trier", "Paul Verhoeven", "Roman Polanski", "Werner Herzog",
        "Jean-Luc Godard", "David Cronenberg", "Robert Altman", "John Cassavetes",
        "Mira Nair", "Takeshi Kitano", "Freddie Francis", "Elvis Presley",
        "David Lean", "Ingmar Bergman", "Roger Corman", "David DeCoteau",
        "François Truffaut", "Pier Paolo Pasolini", "Budd Boetticher", "Wim Wenders",
        "Nicholas Roeg", "John Ford", "Mario Bava", "Akira Kurosawa",
        "Jacques Rivette", "Costa-Gavras", "Louis Malle", "Federico Fellini",
        "George A. Romero", "Otto Preminger", "Herschell Gordon Lewis", "Harmony Korine",
        "Orson Welles", "Norman Jewison", "Curtis Harrington", "Bernardo Bertolucci",
        "Ken Russell", "Krzysztof Kieślowski", "Alejandro Jodorowsky", "Ruggero Deodato",
        "Andy Milligan", "Ted V. Mikels", "Lina Wertmüller", "Carl Theodor Dreyer",
        "Greydon Clark", "Bill Zebub", "Sean Baker", "Andy Warhol",
        "Leos Carax", "Volker Schlöndorff", "Albert Pyun", "Giuseppe Tornatore",
        "Bo Widerberg", "Jackie Collins", "Rick Sloane", "Errol Morris",
        "Gordon Hessler", "Russ Meyer", "Gaspar Noé", "Sion Sono",
        "Peter Greenaway", "Alan Clarke"
    )

    private val authorArchiveIds = mapOf(
        "Martin Scorsese" to "taxi-driver-1976-4-k-remastered-1080p.bluray.dts-hd.ma.x-264",
        "Steven Spielberg" to "jaws-35mm-1080p-avc-aac-2.0",
        "Quentin Tarantino" to "reservoir-dogs-1992_202605",
        "Stanley Kubrick" to "2001-a-space-odyssey-1968_202407",
        "Christopher Nolan" to "memento.-2000.1080p.-blu-ray.x-264.-yify_202510",
        "Ridley Scott" to "blade-runner-1982_202601",
        "Braća Coen" to "fargo-1996_202605",
        "Pedro Almodóvar" to "all-about-my-mother",
        "Paul Thomas Anderson" to "boogie-nights-1997",
        "Denis Villeneuve" to "incendies.-2010.1080p",
        "James Cameron" to "the-terminator-1984_202606",
        "Michael Haneke" to "funny-games_202511",
        "George Lucas" to "american-graffiti-35mm-hd-upscale-lighter",
        "Tim Burton" to "edward-scissorhands_202607",
        "Wes Anderson" to "bottle.-rocket.-1996",
        "Spike Lee" to "Clockers",
        "David Fincher" to "fight-club-1999-35mm-4-k.-scan-1080p-fx-265",
        "Guillermo del Toro" to "el-laberinto-del-fauno-2006",
        "Jerry Bruckheimer" to "top-gun_202611",
        "Peter Jackson" to "king-kong-ultimate-edition",
        "Robert Zemeckis" to "back-to-the-future-part-ii-1989_202610",
        "Russo braća" to "the-gray-man_2022",
        "Alfred Hitchcock" to "filmography-alfred-hitchcock",
        "Francis Ford Coppola" to "filmography-francis-ford-coppola",
        "Brian De Palma" to "brian-de-palma-complete-filmography",
        "Sergio Leone" to "filmography-sergio-leone",
        "David Lynch" to "filmography-david-lynch",
        "Lars von Trier" to "lars-von-trier-filmography",
        "Paul Verhoeven" to "filmography-paul-verhoeven",
        "Roman Polanski" to "roman-polanski-filmography",
        "Werner Herzog" to "filmography-werner-herzog",
        "Jean-Luc Godard" to "jean-luc-godard-the-complete-filmography",
        "David Cronenberg" to "filmography-david-cronenberg",
        "John Cassavetes" to "filmography-john-cassavetes",
        "Mira Nair" to "filmography-mira-nair",
        "Takeshi Kitano" to "filmography-takeshi-kitano",
        "Freddie Francis" to "1987.-dark-tower",
        "Elvis Presley" to "filmography-elvis-presley",
        "David Lean" to "lawrence.of.-arabia.-1962.1080p.-remastered.-blu-ray.-hevc.-eac-3-sartre",
        "Ingmar Bergman" to "filmography-ingmar-bergman",
        "Roger Corman" to "filmography-roger-corman",
        "David DeCoteau" to "filmography-david-decoteau",
        "François Truffaut" to "filmography-francois-truffaut",
        "Pier Paolo Pasolini" to "filmography-pier-paolo-pasolini",
        "Budd Boetticher" to "filmography-budd-boetticher",
        "Wim Wenders" to "filmography-wim-wenders",
        "Nicholas Roeg" to "walkabout-1971-remastered-1080p-blu-ray-hevc-h-265-bone",
        "John Ford" to "3-bad-men-1926_202607",
        "Mario Bava" to "filmography-mario-bava",
        "Akira Kurosawa" to "filmography-akira-kurosawa",
        "Jacques Rivette" to "jacques-rivette-the-complete-filmography",
        "Costa-Gavras" to "filmography-costa-gavras",
        "Louis Malle" to "filmography-louis-malle",
        "Federico Fellini" to "filmography-federico-fellini",
        "George A. Romero" to "filmography-george-a-romero",
        "Otto Preminger" to "filmography-otto-preminger",
        "Herschell Gordon Lewis" to "filmography-herschell-gordon-lewis",
        "Harmony Korine" to "filmography-harmony-korine",
        "Orson Welles" to "filmography-orson-welles",
        "Norman Jewison" to "filmography-norman-jewison",
        "Curtis Harrington" to "filmography-curtis-harrington",
        "Bernardo Bertolucci" to "1987.-the-last-emperor",
        "Ken Russell" to "filmography-ken-russell-no-features",
        "Krzysztof Kieślowski" to "filmography-krzysztof-kieslowski",
        "Alejandro Jodorowsky" to "filmography-alejandro-jodorowsky",
        "Ruggero Deodato" to "filmography-ruggero-deodato",
        "Andy Milligan" to "filmography-andy-milligan",
        "Ted V. Mikels" to "filmography-ted-v-mikels",
        "Lina Wertmüller" to "filmography-lina-wertmuller",
        "Carl Theodor Dreyer" to "filmography-carl-theodor-dreyer",
        "Greydon Clark" to "filmography-greydon-clark",
        "Bill Zebub" to "filmography-bill-zebub",
        "Sean Baker" to "the.-florida.-project.-2017.2160p.-webrip.-3500-mb.-ddp-5.1.x-264-galaxy-rg",
        "Andy Warhol" to "andy-warhol-complete-films-collection",
        "Leos Carax" to "filmography-leos-carax",
        "Volker Schlöndorff" to "filmography-volker-schlondorff",
        "Albert Pyun" to "nemesis.-1992.1080p.-blu-ray.-ddp-2.0.x-265.10bit-galaxy-rg-265",
        "Giuseppe Tornatore" to "filmography-giuseppe-tornatore",
        "Bo Widerberg" to "filmography-bo-widerberg",
        "Jackie Collins" to "filmography-jackie-collins",
        "Rick Sloane" to "filmography-rick-sloane",
        "Errol Morris" to "filmography-errol-morris",
        "Gordon Hessler" to "filmography-gordon-hessler",
        "Russ Meyer" to "filmography-russ-meyer",
        "Gaspar Noé" to "filmography-gaspar-noe",
        "Woody Allen" to "filmography-woody-allen",
        "Robert Altman" to "filmography-robert-altman",
        "Sion Sono" to "filmography-sion-sono",
        "Peter Greenaway" to "filmography-peter-greenaway",
        "Alan Clarke" to "filmography-alan-clarke"
    )

    fun getAuthorArchiveId(authorName: String): String {
        val sbAuthor = SupabaseRepository.getAuthors().find { it.name.equals(authorName, ignoreCase = true) }
        return sbAuthor?.archiveId?.takeIf { it.isNotBlank() }
            ?: authorArchiveIds[authorName]
            ?: ("filmography-" + authorName.lowercase().replace(" ", "-"))
    }

    private val fallbackAuthorImages = mapOf(
        "Martin Scorsese" to "https://upload.wikimedia.org/wikipedia/commons/thumb/1/1c/Martin_Scorsese_Berlinale_2010_%28cropped2%29.jpg/400px-Martin_Scorsese_Berlinale_2010_%28cropped2%29.jpg",
        "Steven Spielberg" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/67/Steven_Spielberg_by_Gage_Skidmore.jpg/400px-Steven_Spielberg_by_Gage_Skidmore.jpg",
        "Quentin Tarantino" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0b/Quentin_Tarantino_by_Gage_Skidmore.jpg/400px-Quentin_Tarantino_by_Gage_Skidmore.jpg",
        "Stanley Kubrick" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/07/Stanley_Kubrick_on_the_set_of_Barry_Lyndon_%281975_publicity_photo%29.jpg/400px-Stanley_Kubrick_on_the_set_of_Barry_Lyndon_%281975_publicity_photo%29.jpg",
        "Christopher Nolan" to "https://upload.wikimedia.org/wikipedia/commons/thumb/9/95/Christopher_Nolan_Cannes_2018.jpg/400px-Christopher_Nolan_Cannes_2018.jpg",
        "Ridley Scott" to "https://upload.wikimedia.org/wikipedia/commons/thumb/1/12/Ridley_Scott_by_Gage_Skidmore.jpg/400px-Ridley_Scott_by_Gage_Skidmore.jpg",
        "Braća Coen" to "https://upload.wikimedia.org/wikipedia/commons/thumb/1/17/Coen_brothers_Cannes_2015_2.jpg/400px-Coen_brothers_Cannes_2015_2.jpg",
        "Pedro Almodóvar" to "https://upload.wikimedia.org/wikipedia/commons/thumb/7/73/Pedro_Almod%C3%B3var_at_Premios_Goya_2017_2_%28cropped%29.jpg/400px-Pedro_Almod%C3%B3var_at_Premios_Goya_2017_2_%28cropped%29.jpg",
        "Paul Thomas Anderson" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/05/Paul_Thomas_Anderson_2018.jpg/400px-Paul_Thomas_Anderson_2018.jpg",
        "Denis Villeneuve" to "https://upload.wikimedia.org/wikipedia/commons/thumb/5/59/Denis_Villeneuve_Cannes_2018.jpg/400px-Denis_Villeneuve_Cannes_2018.jpg",
        "James Cameron" to "https://upload.wikimedia.org/wikipedia/commons/thumb/f/fe/James_Cameron_by_Gage_Skidmore.jpg/400px-James_Cameron_by_Gage_Skidmore.jpg",
        "Michael Haneke" to "https://upload.wikimedia.org/wikipedia/commons/thumb/9/9a/Michael_Haneke_2009.jpg/400px-Michael_Haneke_2009.jpg",
        "George Lucas" to "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a0/George_Lucas_cropped_2009.jpg/400px-George_Lucas_cropped_2009.jpg",
        "Tim Burton" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/64/Tim_Burton_by_Gage_Skidmore_2.jpg/400px-Tim_Burton_by_Gage_Skidmore_2.jpg",
        "Wes Anderson" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/60/Wes_Anderson_at_Berlinale_2018_%28cropped%29.jpg/400px-Wes_Anderson_at_Berlinale_2018_%28cropped%29.jpg",
        "Spike Lee" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/65/Spike_Lee_Cannes_2018.jpg/400px-Spike_Lee_Cannes_2018.jpg",
        "David Fincher" to "https://upload.wikimedia.org/wikipedia/commons/thumb/3/3e/David_Fincher_%282012%29.jpg/400px-David_Fincher_%282012%29.jpg",
        "Guillermo del Toro" to "https://upload.wikimedia.org/wikipedia/commons/thumb/2/23/Guillermo_del_Toro_in_2017.jpg/400px-Guillermo_del_Toro_in_2017.jpg",
        "Jerry Bruckheimer" to "https://upload.wikimedia.org/wikipedia/commons/thumb/5/54/Jerry_Bruckheimer_by_Gage_Skidmore.jpg/400px-Jerry_Bruckheimer_by_Gage_Skidmore.jpg",
        "Peter Jackson" to "https://upload.wikimedia.org/wikipedia/commons/thumb/4/4a/Peter_Jackson_SDCC_2014.jpg/400px-Peter_Jackson_SDCC_2014.jpg",
        "Robert Zemeckis" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/0b/Robert_Zemeckis_%22Flight%22_premiere_%28cropped%29.jpg/400px-Robert_Zemeckis_%22Flight%22_premiere_%28cropped%29.jpg",
        "Russo braća" to "https://upload.wikimedia.org/wikipedia/commons/thumb/2/2c/Anthony_and_Joe_Russo_by_Gage_Skidmore.jpg/400px-Anthony_and_Joe_Russo_by_Gage_Skidmore.jpg",
        "Alfred Hitchcock" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/67/Alfred_Hitchcock_by_Jack_Mitchell_1965_-_restored_1.jpg/400px-Alfred_Hitchcock_by_Jack_Mitchell_1965_-_restored_1.jpg",
        "Francis Ford Coppola" to "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e0/Francis_Ford_Coppola_1976.jpg/400px-Francis_Ford_Coppola_1976.jpg",
        "Woody Allen" to "https://upload.wikimedia.org/wikipedia/commons/thumb/8/89/Woody_Allen_Cannes_2016.jpg/400px-Woody_Allen_Cannes_2016.jpg",
        "Brian De Palma" to "https://upload.wikimedia.org/wikipedia/commons/thumb/6/69/Brian_De_Palma_Venice_2007.jpg/400px-Brian_De_Palma_Venice_2007.jpg",
        "Sergio Leone" to "https://upload.wikimedia.org/wikipedia/commons/thumb/7/7b/Sergio_Leone_1984.jpg/400px-Sergio_Leone_1984.jpg",
        "David Lynch" to "https://upload.wikimedia.org/wikipedia/commons/thumb/3/3e/David_Lynch_Cannes_2017.jpg/400px-David_Lynch_Cannes_2017.jpg",
        "Lars von Trier" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/03/Lars_von_Trier_-_2011_Cannes_Film_Festival.jpg/400px-Lars_von_Trier_-_2011_Cannes_Film_Festival.jpg",
        "Paul Verhoeven" to "https://upload.wikimedia.org/wikipedia/commons/thumb/c/cd/Paul_Verhoeven_%282016%29.jpg/400px-Paul_Verhoeven_%282016%29.jpg",
        "Roman Polanski" to "https://upload.wikimedia.org/wikipedia/commons/thumb/d/d3/Roman_Polanski_at_Cannes_2013.jpg/400px-Roman_Polanski_at_Cannes_2013.jpg",
        "Werner Herzog" to "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e9/Werner_Herzog_%282018%29.jpg/400px-Werner_Herzog_%282018%29.jpg",
        "Jean-Luc Godard" to "https://upload.wikimedia.org/wikipedia/commons/thumb/9/91/Jean-Luc_Godard_1968.jpg/400px-Jean-Luc_Godard_1968.jpg",
        "David Cronenberg" to "https://upload.wikimedia.org/wikipedia/commons/thumb/9/9a/David_Cronenberg_at_Cannes_2014.jpg/400px-David_Cronenberg_at_Cannes_2014.jpg",
        "Robert Altman" to "https://upload.wikimedia.org/wikipedia/commons/thumb/8/87/Robert_Altman_1983.jpg/400px-Robert_Altman_1983.jpg",
        "John Cassavetes" to "https://upload.wikimedia.org/wikipedia/commons/thumb/b/b5/John_Cassavetes_%281969%29.jpg/400px-John_Cassavetes_%281969%29.jpg",
        "Mira Nair" to "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e6/Mira_Nair.jpg/400px-Mira_Nair.jpg",
        "Takeshi Kitano" to "https://upload.wikimedia.org/wikipedia/commons/thumb/5/5e/Takeshi_Kitano.jpg/400px-Takeshi_Kitano.jpg",
        "Elvis Presley" to "https://upload.wikimedia.org/wikipedia/commons/thumb/9/99/Elvis_Presley_promoting_Jailhouse_Rock.jpg/400px-Elvis_Presley_promoting_Jailhouse_Rock.jpg",
        "David Lean" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/07/David_Lean.jpg/400px-David_Lean.jpg",
        "Ingmar Bergman" to "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f6/Ingmar_Bergman_1960.jpg/400px-Ingmar_Bergman_1960.jpg",
        "Roger Corman" to "https://upload.wikimedia.org/wikipedia/commons/thumb/0/06/Roger_Corman_2010.jpg/400px-Roger_Corman_2010.jpg",
        "François Truffaut" to "https://upload.wikimedia.org/wikipedia/commons/thumb/4/4c/Fran%C3%A7ois_Truffaut_%281980%29.jpg/400px-Fran%C3%A7ois_Truffaut_%281980%29.jpg",
        "Pier Paolo Pasolini" to "https://upload.wikimedia.org/wikipedia/commons/thumb/f/fd/Pier_Paolo_Pasolini_1960s.jpg/400px-Pier_Paolo_Pasolini_1960s.jpg",
        "Wim Wenders" to "https://upload.wikimedia.org/wikipedia/commons/thumb/e/e5/Wim_Wenders_-_Berlinale_2015.jpg/400px-Wim_Wenders_-_Berlinale_2015.jpg",
        "John Ford" to "https://upload.wikimedia.org/wikipedia/commons/thumb/2/22/John_Ford_1946.jpg/400px-John_Ford_1946.jpg",
        "Akira Kurosawa" to "https://upload.wikimedia.org/wikipedia/commons/thumb/3/39/Akira_Kurosawa_in_1953.jpg/400px-Akira_Kurosawa_in_1953.jpg",
        "Federico Fellini" to "https://upload.wikimedia.org/wikipedia/commons/thumb/8/87/Fellini.jpg/400px-Fellini.jpg",
        "Orson Welles" to "https://upload.wikimedia.org/wikipedia/commons/thumb/3/39/Orson_Welles_1937.jpg/400px-Orson_Welles_1937.jpg",
        "Bernardo Bertolucci" to "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f6/Bernardo_Bertolucci_1975.jpg/400px-Bernardo_Bertolucci_1975.jpg",
        "Alejandro Jodorowsky" to "https://upload.wikimedia.org/wikipedia/commons/thumb/5/5f/Alejandro_Jodorowsky_at_Cannes.jpg/400px-Alejandro_Jodorowsky_at_Cannes.jpg",
        "Sean Baker" to "https://upload.wikimedia.org/wikipedia/commons/thumb/c/ca/Sean_Baker_2017.jpg/400px-Sean_Baker_2017.jpg",
        "Gaspar Noé" to "https://upload.wikimedia.org/wikipedia/commons/thumb/2/2b/Gaspar_No%C3%A9_Cannes_2015.jpg/400px-Gaspar_No%C3%A9_Cannes_2015.jpg",
        "Peter Greenaway" to "https://upload.wikimedia.org/wikipedia/commons/thumb/7/75/Peter_Greenaway_2013.jpg/400px-Peter_Greenaway_2013.jpg"
    )

    var staticAuthorImages: Map<String, String> = fallbackAuthorImages
        private set

    var staticFranchiseImages: Map<String, String> = emptyMap()
        private set

    private val movieBaseQuery = "mediatype:movies AND (collection:feature_films OR collection:opensource_movies OR collection:SciFi_Films OR collection:film_noir) AND -collection:television AND -subject:news AND -subject:animation AND -subject:cartoon"

    val homeMovieRowDefinitions = listOf(
        GenreOption("Top 10 danas", movieBaseQuery, "downloads desc"),
        GenreOption("Filmografije i Kolekcije Autora", "", "", isAuthorCollection = true),
        GenreOption("Filmske Franšize", "", "", isFranchiseCollection = true),
        GenreOption("Klasici i Najgledanije", movieBaseQuery, "downloads desc"),
        GenreOption(
            "Ex-Yu klasici",
            "mediatype:(movies OR web) AND (language:(Croatian OR Serbian OR \"Serbo-Croatian\" OR Bosnian OR Slovenian OR Macedonian) OR subject:(Yugoslavia OR \"Jadran Film\" OR \"Avala Film\" OR \"Zagreb Film\" OR \"domaci film\"))",
            "downloads desc"
        )
    )

    val individualMovieGenres = listOf(
        // 1. red (6 kategorija)
        GenreOption("Sci-Fi klasici", "$movieBaseQuery AND subject:(sci-fi OR \"science fiction\")"),
        GenreOption("Akcija i avantura", "$movieBaseQuery AND subject:(action OR adventure)"),
        GenreOption("Triler i misterija", "$movieBaseQuery AND subject:(thriller OR mystery OR noir)"),
        GenreOption("Komedija", "$movieBaseQuery AND subject:comedy"),
        GenreOption("Božićni", "$movieBaseQuery AND subject:(christmas OR holiday OR family)"),
        GenreOption("Drama", "$movieBaseQuery AND subject:drama"),
        // 2. red (7 kategorija + 18+ kad je otključan)
        GenreOption("Krimi", "$movieBaseQuery AND subject:(crime OR gangster)"),
        GenreOption("Romantični", "$movieBaseQuery AND subject:romance"),
        GenreOption("Vestern", "$movieBaseQuery AND subject:western"),
        GenreOption("Ratni", "$movieBaseQuery AND subject:war"),
        GenreOption("Povijesni", "$movieBaseQuery AND subject:(history OR historical OR biblical)"),
        GenreOption(
            title = "Vremeplov",
            query = "$movieBaseQuery AND year:[1900 TO 1969]",
            defaultSort = "downloads desc",
            isTimeMachineCategory = true
        ),
        GenreOption("Horor", "$movieBaseQuery AND subject:horror"),
        GenreOption(
            title = "18+ / Erotski",
            query = "mediatype:movies AND (collection:(adultvhs OR mensmagazines_post70s) OR subject:(erotica OR porn OR \"adult film\" OR nsfw OR \"vintage porn\" OR sex) OR creator:(\"alpha france\" OR \"jess franco\" OR \"tinto brass\"))",
            defaultSort = "downloads desc",
            isAdultCategory = true
        )
    )

    val movieGenreDefinitions = homeMovieRowDefinitions + individualMovieGenres

    fun getAvailableSidebarMovieGenres(): List<GenreOption> {
        return individualMovieGenres.filter { !it.isAdultCategory || isAdultCategoryUnlocked }
    }

    val animationGenreDefinitions = listOf(
        GenreOption("Top 10 animiranih", "mediatype:movies AND (subject:animation OR subject:cartoon)", "downloads desc", isAnimationCategory = true),
        GenreOption("Disney i Pixar klasici", "mediatype:movies AND (title:(disney OR pixar OR \"walt disney\" OR mickey))", "downloads desc", isAnimationCategory = true),
        GenreOption("Disney kratki crtići", "mediatype:movies AND title:(\"walt disney\" OR \"mickey mouse\" OR \"donald duck\" OR \"silly symphonies\" OR goofy)", "downloads desc", isAnimationCategory = true),
        GenreOption("Animirani filmovi", "mediatype:movies AND (subject:animation OR collection:animationandcartoons)", "downloads desc", isAnimationCategory = true),
        GenreOption("Klasični crtići", "mediatype:movies AND (title:(\"looney tunes\" OR \"tom and jerry\" OR popeye OR \"bugs bunny\" OR \"pink panther\"))", "downloads desc", isAnimationCategory = true),
        GenreOption("Ex-Yu crtići", "mediatype:(movies OR web) AND (subject:\"Zagreb Film\" OR creator:\"Zagreb Film\" OR title:(\"Profesor Baltazar\" OR \"Čudesna šuma\" OR \"Šegrt Hlapić\" OR \"Surogat\"))", "downloads desc", isAnimationCategory = true),
        GenreOption("Animirane serije", "mediatype:movies AND (subject:animation OR subject:cartoon) AND subject:\"tv series\"", "downloads desc", isAnimationCategory = true, isSeriesCategory = true)
    )

    private val seriesBaseQuery = "mediatype:movies AND (collection:classic_tv_1990s OR collection:classic_tv_1980s OR collection:classic_tv_1970s OR subject:\"tv series\") AND -subject:news AND -subject:animation AND -subject:cartoon"

    val seriesGenreDefinitions = listOf(
        GenreOption("Top 10 serija danas", seriesBaseQuery, "downloads desc", isSeriesCategory = true),
        GenreOption("Ex-Yu serije", "mediatype:movies AND language:(Croatian OR Serbian OR \"Serbo-Croatian\" OR Bosnian)", "downloads desc", isSeriesCategory = true),
        GenreOption("Krimi, detektivske i triler serije", "$seriesBaseQuery AND subject:(crime OR detective OR mystery OR thriller)", "downloads desc", isSeriesCategory = true),
        GenreOption("Sci-Fi i fantastika serije", "$seriesBaseQuery AND subject:(sci-fi OR \"science fiction\" OR fantasy)", "downloads desc", isSeriesCategory = true),
        GenreOption("Komedije i sitcomi", "$seriesBaseQuery AND subject:(comedy OR sitcom)", "downloads desc", isSeriesCategory = true),
        GenreOption("Avanturističke serije", "$seriesBaseQuery AND subject:adventure", "downloads desc", isSeriesCategory = true),
        GenreOption("Dramske i obiteljske serije", "$seriesBaseQuery AND subject:(drama OR family OR western)", "downloads desc", isSeriesCategory = true)
    )

    private val concertBaseQuery = "mediatype:movies AND collection:vhsconcerts_music"

    val concertGenreDefinitions = listOf(
        GenreOption("Top 10 Koncerti", concertBaseQuery, "downloads desc", isConcertCategory = true),
        GenreOption("Rock i Metal", "$concertBaseQuery AND subject:(rock OR metal OR punk)", "downloads desc", isConcertCategory = true),
        GenreOption("Pop glazba", "$concertBaseQuery AND subject:(pop OR \"pop music\")", "downloads desc", isConcertCategory = true),
        GenreOption("Klasika i Jazz", "$concertBaseQuery AND subject:(classical OR jazz OR blues)", "downloads desc", isConcertCategory = true)
    )

    private val _selectedTab = MutableStateFlow(ContentTab.MOVIES)
    val selectedTab: StateFlow<ContentTab> = _selectedTab

    private val _movieCategories = MutableStateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>>(emptyList())
    val movieCategories: StateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>> = _movieCategories

    private val _animationCategories = MutableStateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>>(emptyList())
    val animationCategories: StateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>> = _animationCategories

    private val _seriesCategories = MutableStateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>>(emptyList())
    val seriesCategories: StateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>> = _seriesCategories

    private val _concertCategories = MutableStateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>>(emptyList())
    val concertCategories: StateFlow<List<Pair<GenreOption, List<ArchiveMovie>>>> = _concertCategories

    private val _heroMovies = MutableStateFlow<List<Pair<ArchiveMovie, Boolean>>>(emptyList())
    val heroMovies: StateFlow<List<Pair<ArchiveMovie, Boolean>>> = _heroMovies

    private val _activeHeroIndex = MutableStateFlow(0)
    val activeHeroIndex: StateFlow<Int> = _activeHeroIndex

    private var carouselJob: Job? = null

    private val _favoriteMovies = MutableStateFlow<List<ArchiveMovie>>(emptyList())
    val favoriteMovies: StateFlow<List<ArchiveMovie>> = _favoriteMovies

    private val _isLoading = MutableStateFlow(true)
    val isLoading: StateFlow<Boolean> = _isLoading

    private val _loadingStatusMessage = MutableStateFlow("Pokretanje kataloga...")
    val loadingStatusMessage: StateFlow<String> = _loadingStatusMessage

    private val _globalSearchResults = MutableStateFlow<List<RatedMovie>>(emptyList())
    val globalSearchResults: StateFlow<List<RatedMovie>> = _globalSearchResults

    private val _isSearchingGlobal = MutableStateFlow(false)
    val isSearchingGlobal: StateFlow<Boolean> = _isSearchingGlobal

    private val _currentSearchQuery = MutableStateFlow("")
    val currentSearchQuery: StateFlow<String> = _currentSearchQuery

    private var searchJob: Job? = null
    private var genreJob: Job? = null

    private val _selectedGenre = MutableStateFlow<GenreOption?>(null)
    val selectedGenre: StateFlow<GenreOption?> = _selectedGenre

    // Podkategorija za 18+: "SOFT" (erotski filmovi, trileri, komedije, dokumentarci) ili "HARD" (eksplicitni XXX)
    private val _adultSubFilter = MutableStateFlow("SOFT")
    val adultSubFilter: StateFlow<String> = _adultSubFilter

    fun setAdultSubFilter(sub: String) {
        if (_adultSubFilter.value != sub) {
            _adultSubFilter.value = sub
            savedGenreScrollIndex = 0
            savedGenreScrollOffset = 0
            clearLastFocusedMovie()
            loadGenrePage(1)
        }
    }

    private val _genreMovies = MutableStateFlow<List<RatedMovie>>(emptyList())
    val genreMovies: StateFlow<List<RatedMovie>> = _genreMovies

    private val _isGenreLoading = MutableStateFlow(false)
    val isGenreLoading: StateFlow<Boolean> = _isGenreLoading

    private val _currentGenrePage = MutableStateFlow(1)
    val currentGenrePage: StateFlow<Int> = _currentGenrePage

    private val _totalGenrePages = MutableStateFlow(1)
    val totalGenrePages: StateFlow<Int> = _totalGenrePages

    private val _totalGenreMoviesCount = MutableStateFlow(0)
    val totalGenreMoviesCount: StateFlow<Int> = _totalGenreMoviesCount

    private val _timeMachineDecade = MutableStateFlow("ALL")
    val timeMachineDecade: StateFlow<String> = _timeMachineDecade

    fun setTimeMachineDecade(decadeKey: String) {
        if (_timeMachineDecade.value == decadeKey) return
        _timeMachineDecade.value = decadeKey
        savedGenreScrollIndex = 0
        savedGenreScrollOffset = 0
        clearGenreLru()
        _genreMovies.value = emptyList()
        loadGenrePage(1)
    }

    private val _lastFocusedMovieId = MutableStateFlow<String?>(null)
    val lastFocusedMovieId: StateFlow<String?> = _lastFocusedMovieId

    private val _lastFocusedRowTitle = MutableStateFlow<String?>(null)
    val lastFocusedRowTitle: StateFlow<String?> = _lastFocusedRowTitle

    var savedGenreScrollIndex: Int = 0
    var savedGenreScrollOffset: Int = 0
    var savedHomeScrollIndex: Int = 0
    var savedHomeScrollOffset: Int = 0

    fun rememberSelectedItem(movie: ArchiveMovie, rowTitle: String? = null) {
        _lastFocusedMovieId.value = movie.identifier
        if (rowTitle != null) {
            _lastFocusedRowTitle.value = rowTitle
        }
    }

    fun clearLastFocusedMovie() {
        _lastFocusedMovieId.value = null
    }

    val pageSize = 36

    private val isAdultCategoryUnlocked: Boolean
        get() = AppUpdateManager.is18PlusEnabled(getApplication())

    private var unlockedAdultMovies: List<ArchiveMovie> = emptyList()

    fun setAdultCategoryUnlocked(unlocked: Boolean) {
        AppUpdateManager.set18PlusEnabled(getApplication(), unlocked)
        viewModelScope.launch {
            if (unlocked && (SupabaseRepository.getStore()?.countCatalog("media_type = 'movie' AND is_adult = 1") ?: 0) == 0 && unlockedAdultMovies.isEmpty()) {
                val adultGenre = individualMovieGenres.firstOrNull { it.isAdultCategory }
                if (adultGenre != null) {
                    val fetched = fetchFromArchiveFallback(
                        query = adultGenre.query,
                        rows = 40,
                        page = 1,
                        excludeAdult = false,
                        isAdultCategory = true
                    )
                    unlockedAdultMovies = fetched.map { it.movie }.take(20)
                }
            }
            rebuildCategoriesFromSupabase()
        }
    }

    @Volatile
    private var cachedSnapshot: CatalogSnapshot? = null

    private val genreLruCache = object : LinkedHashMap<String, List<RatedMovie>>(12, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, List<RatedMovie>>?): Boolean = size > 8
    }

    @Synchronized
    private fun getGenreFromLru(key: String): List<RatedMovie>? = genreLruCache[key]

    @Synchronized
    private fun putGenreToLru(key: String, list: List<RatedMovie>) {
        if (list.isNotEmpty()) {
            genreLruCache[key] = list
        }
    }

    @Synchronized
    private fun clearGenreLru() {
        genreLruCache.clear()
    }

    init {
        viewModelScope.launch(Dispatchers.IO) {
            loadFavorites()
        }

        SupabaseRepository.onSyncStatusChanged = { msg ->
            _loadingStatusMessage.value = msg
        }

        viewModelScope.launch {
            _loadingStatusMessage.value = "Čitanje lokalnog spremnika..."
            withContext(Dispatchers.IO) {
                SupabaseRepository.init(application)
            }
            if (SupabaseRepository.getTotalCatalogCount() > 0) {
                rebuildCategoriesFromSupabase()
                _isLoading.value = false
            }
            loadAllContent()
        }

        viewModelScope.launch(Dispatchers.IO) {
            while (isActive) {
                delay(180_000L)
                trimAppMemory()
            }
        }
    }

    fun trimAppMemory() {
        try {
            SupabaseRepository.trimMemoryCaches()
            Coil.imageLoader(getApplication()).memoryCache?.clear()
        } catch (_: Exception) {
        }
    }

    override fun onCleared() {
        super.onCleared()
        trimAppMemory()
    }

    private fun loadFavorites() {
        val json = prefs.getString("favorites", "[]")
        if (json != null) {
            try {
                val list = favoritesAdapter.fromJson(json) ?: emptyList()
                _favoriteMovies.value = list
            } catch (e: Exception) {
                e.printStackTrace()
            }
        }
    }

    fun isFavorite(identifier: String): Boolean {
        return _favoriteMovies.value.any { it.identifier == identifier }
    }

    fun toggleFavorite(movie: ArchiveMovie) {
        val currentList = _favoriteMovies.value.toMutableList()
        val exists = currentList.any { it.identifier == movie.identifier }

        if (exists) {
            currentList.removeAll { it.identifier == movie.identifier }
        } else {
            currentList.add(movie)
        }

        _favoriteMovies.value = currentList
        prefs.edit().putString("favorites", favoritesAdapter.toJson(currentList)).apply()
    }

    fun selectTab(tab: ContentTab) {
        savedHomeScrollIndex = 0
        savedHomeScrollOffset = 0
        _lastFocusedMovieId.value = null
        _lastFocusedRowTitle.value = null
        _selectedTab.value = tab
    }

    fun setActiveHeroIndex(index: Int) {
        if (index in _heroMovies.value.indices) {
            _activeHeroIndex.value = index
            startHeroCarousel()
        }
    }

    private fun isBlockedRegionalOrArabic(textBlob: String): Boolean {
        if (blockedUnicodeScriptRegex.containsMatchIn(textBlob)) {
            return true
        }
        val lower = textBlob.lowercase()
        return blockedRegionalWordRegex.containsMatchIn(lower)
    }

    private val strictBannedRegionRegex = Regex(
        """(?i)(?:\b(?:korean|kor|chinese|chi|mandarin|cantonese|taiwan|taiwanese|hong\s*kong|hk|""" +
            """hindi|bollywood|tollywood|kollywood|telugu|tamil|urdu|punjabi|bengali|malayalam|marathi|gujarati|kannada|""" +
            """malay|malaysia|indonesian|indonesia|tagalog|bahasa|sinetron|telenovela|""" +
            """thai|tha|vietnamese|vie|arabic|arab|islam|quran|muslim|sheikh|persian|farsi|""" +
            """turkish|tur|greek|gre|ell|romanian|ron|""" +
            """hentai|ecchi|yaoi|yuri|kamen\s+rider|ultraman|super\s+sentai|gundam|doraemon)\b|""" +
            """[\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF\u0370-\u03FF\u0400-\u04FF\u0600-\u06FF\u0750-\u077F\u0900-\u0D7F])"""
    )

    private val allowedLanguagesSet = setOf(
        "en", "hr", "sr", "bs", "sl", "mk", "sh",
        "fr", "de", "it", "es", "pt", "nl", "sv", "da", "no", "fi",
        "pl", "cs", "sk", "hu", "is", "lv", "lt", "et", "la", "xx", "und"
    )

    private val allowedCountriesSet = setOf(
        "US", "GB", "UK", "CA", "AU", "NZ", "IE",
        "HR", "RS", "BA", "SI", "MK", "ME", "YU",
        "FR", "DE", "IT", "ES", "PT", "NL", "BE", "SE", "DK", "NO", "FI", "AT", "CH",
        "PL", "CZ", "SK", "XC", "HU", "IS", "LV", "LT", "EE"
    )

    private val bannedLanguagesSet = setOf(
        "ko", "zh", "cn", "hi", "ta", "te", "ml", "kn", "bn", "mr", "pa", "ur",
        "ms", "id", "tl", "th", "vi", "ar", "fa", "tr", "el", "ru", "uk", "ro"
    )

    private val bannedCountriesSet = setOf(
        "KR", "CN", "TW", "HK", "JP", "IN", "MY", "ID", "PH", "TH", "VN",
        "SA", "AE", "EG", "TR", "GR", "RU", "UA", "RO"
    )

    private val allowedHollywoodEuEnglishRegex = Regex(
        """(?i)\b(?:hollywood|warner|universal|paramount|columbia|sony|20th\s+century|disney|pixar|mgm|lionsgate|""" +
            """new\s+line|miramax|a24|dreamworks|bbc|itv|hbo|canal\+|gaumont|pathe|studio\s+canal|tf1|zdf|ard|rai|""" +
            """cinecitta|medusa|atresmedia|rtve|telecinco|usa|united\s+states|american|uk|united\s+kingdom|british|""" +
            """canada|canadian|australia|australian|new\s+zealand|ireland|irish|""" +
            """france|french|germany|german|italy|italian|spain|spanish|portugal|portuguese|""" +
            """netherlands|dutch|belgium|belgian|sweden|swedish|denmark|danish|norway|norwegian|finland|finnish|""" +
            """austria|austrian|switzerland|swiss|poland|polish|czech|hungary|hungarian|""" +
            """croatia|croatian|serbia|serbian|bosnia|bosnian|slovenia|slovenian|yugoslavia|yugoslav)\b"""
    )

    private fun isExplicitAuthorFilmographyItem(item: SupabaseCatalogItem): Boolean {
        val aidLow = item.archiveId.lowercase()
        if (aidLow.contains("filmography") || aidLow.contains("complete-films")) return true
        val baseId = aidLow.substringBefore(",tmdb-").substringBefore(",mp4").trim()
        return baseId in authorArchiveIds.values.map { it.lowercase() }
    }

    private fun isProtectedCuratedOrClassicItem(item: SupabaseCatalogItem): Boolean {
        if (item.mediaType == "series") return false
        if (isExplicitAuthorFilmographyItem(item)) return true
        val lang = item.originalLanguage.trim().lowercase()
        if (lang in bannedLanguagesSet) return false
        // Kultni svjetski klasici i autorski filmovi s visokom TMDB ocjenom (Stalker, Kurosawa, Kitano, Hausu, Jodorowsky...)
        if (item.tmdbId > 0 && item.rating >= 7.3 && item.popularityScore >= 800.0) return true
        return false
    }

    private fun isAllowedRegionAndLanguage(item: SupabaseCatalogItem): Boolean {
        if (isExYuItem(item)) return true
        if (nonLatinTitleRegex.containsMatchIn(item.title)) return false
        if (isExplicitAuthorFilmographyItem(item)) return true

        val lang = item.originalLanguage.trim().lowercase()
        val countries = item.productionCountries.map { it.trim().uppercase() }.toSet()

        // Isključi brazilski portugalac (BR bez PT)
        if (lang == "pt" && "BR" in countries && "PT" !in countries) return false

        val langOk = lang in allowedLanguagesSet
        val countryOk = countries.any { it in allowedCountriesSet }

        if (lang in bannedLanguagesSet) return false
        if (countries.any { it in bannedCountriesSet } && !(langOk && countryOk)) return false
        if (isProtectedCuratedOrClassicItem(item)) return true

        // Kad R2/baza ima popunjen jezik ili državu, zahtijevaj Hollywood / englesko govorno područje / EU produkciju
        if (lang.isNotEmpty() || countries.isNotEmpty()) {
            val lPass = lang.isEmpty() || langOk
            val cPass = countries.isEmpty() || countryOk
            return lPass && cPass
        }

        val blob = "${item.title} ${item.archiveId} ${item.streamUrl} ${item.descriptionHr}"
        if (blockedRegionalWordRegex.containsMatchIn(blob.lowercase())) return false
        if (strictBannedRegionRegex.containsMatchIn(blob)) return false

        // Kad original_language i production_countries još nisu upisani u bazu, pusti samo ako ima pozitivan signal mainstream zapadne produkcije
        if (mainstreamStudioOrLangRegex.containsMatchIn(blob) || allowedHollywoodEuEnglishRegex.containsMatchIn(blob)) {
            return true
        }
        return item.popularityScore >= 2500.0
    }

    private fun isNonMainstreamRegionalItem(item: SupabaseCatalogItem): Boolean {
        if (!isAllowedRegionAndLanguage(item)) return true
        if (isExYuItem(item)) return false

        val lang = item.originalLanguage.trim().lowercase()
        val countries = item.productionCountries.map { it.trim().uppercase() }.toSet()
        if (lang in allowedLanguagesSet && (countries.isEmpty() || countries.any { it in allowedCountriesSet })) {
            return false
        }

        val blob = "${item.title} ${item.archiveId} ${item.streamUrl} ${item.descriptionHr}"
        if (mainstreamStudioOrLangRegex.containsMatchIn(blob) || allowedHollywoodEuEnglishRegex.containsMatchIn(blob)) {
            return false
        }
        return item.popularityScore < 350.0
    }

    private fun isTimelessPre1970Blockbuster(item: SupabaseCatalogItem): Boolean {
        if (isExYuItem(item)) return true
        if (!isAllowedRegionAndLanguage(item)) return false
        return item.tmdbId > 0 && item.rating >= 7.8 && item.popularityScore >= 2500.0
    }

    private fun computeDisplaySortScore(item: SupabaseCatalogItem): Double {
        if (!isAllowedRegionAndLanguage(item)) {
            return -500_000.0 + (item.rating * 50.0)
        }

        val isExYu = isExYuItem(item)
        val isLowVoteObscure = !isExYu && item.popularityScore < 300.0
        val obscurePenalty = if (isLowVoteObscure) -18_000.0 else 0.0

        val eraBoost = when {
            item.releaseYear >= 2021 -> 4_500.0
            item.releaseYear >= 2015 -> 3_600.0
            item.releaseYear >= 2005 -> 2_700.0
            item.releaseYear >= 1995 -> 1_900.0
            item.releaseYear >= 1980 -> 1_100.0
            item.releaseYear >= 1970 -> 400.0
            else -> -4_500.0
        }

        val langCountryBonus = when {
            isExYu -> 2_200.0
            item.originalLanguage == "en" -> 1_800.0
            item.originalLanguage in allowedLanguagesSet -> 1_200.0
            else -> 0.0
        }

        // Prednost novijim godinama i stvarnoj popularnosti uz TMDB ocjenu, dok opskurni filmovi s <300 glasova ne idu na prvu stranicu
        return (item.rating * 1_100.0) + eraBoost + langCountryBonus + (item.popularityScore * 1.35) + obscurePenalty
    }

    private fun rankCatalogItemsForDisplay(items: List<SupabaseCatalogItem>): List<SupabaseCatalogItem> {
        if (items.size <= 1) return items
        return items
            .map { it to computeDisplaySortScore(it) }
            .sortedWith(
                compareByDescending<Pair<SupabaseCatalogItem, Double>> { it.second }
                    .thenByDescending { it.first.releaseYear }
                    .thenByDescending { it.first.rating }
            )
            .map { it.first }
    }
    private fun isBlockedSpecificAdult(item: SupabaseCatalogItem): Boolean {
        val rawBlob = "${item.title} ${item.archiveId} ${item.descriptionHr} ${item.genres.joinToString(" ")}"
        if (blockedMaleGayRegex.containsMatchIn(rawBlob)) return true
        val blob = rawBlob.lowercase()
        return blockedSpecificAdultKeywords.any { blob.contains(it) } || isBlockedRegionalOrArabic(blob)
    }

    private fun isAdultOrEroticItem(item: SupabaseCatalogItem): Boolean {
        if (item.genres.any { g ->
                val gl = g.lowercase()
                gl.contains("18+") || gl.contains("erotsk") || gl.contains("erotic")
            }
        ) {
            return true
        }
        val titleAndId = "${item.title} ${item.archiveId}".lowercase()
        if (titleAndId.contains("the hustler") || titleAndId.contains("border caballero") || titleAndId.contains("odissea")) {
            return false
        }
        return adultLongKeywords.any { titleAndId.contains(it) } ||
            adultShortRegexes.any { it.containsMatchIn(titleAndId) } ||
            hardcoreXxxKeywords.any { titleAndId.contains(it) }
    }

    private fun isSoftAdultItem(item: SupabaseCatalogItem): Boolean {
        if (item.genres.any { it.equals("18+ Soft", ignoreCase = true) }) return true
        if (item.genres.any { it.equals("18+ Hard", ignoreCase = true) }) return false

        val genresLower = item.genres.joinToString(" ").lowercase()
        val blob = "${item.title} ${item.archiveId} $genresLower".lowercase()

        if (softEroticKeywords.any { blob.contains(it) }) return true
        if (hardcoreXxxKeywords.any { "${item.title} ${item.archiveId}".lowercase().contains(it) }) return false

        val hasMainstreamGenre = listOf(
            "triler", "thriller", "komedija", "comedy", "dokumentar", "documentary",
            "drama", "romanti", "romance", "misterija", "mystery"
        ).any { genresLower.contains(it) }

        return hasMainstreamGenre || item.tmdbId > 0
    }

    private fun isAnimatedItem(item: SupabaseCatalogItem): Boolean {
        if (item.genres.any { it.lowercase() in animGenresSet }) return true
        // Filmovi s TMDB ID-em imaju točne TMDB žanrove u bazi — ne nagađaj po podnizovima naslova
        if (item.tmdbId > 0) return false
        val blob = "${item.title} ${item.archiveId}".lowercase()
        return animationKeywords.any { blob.contains(it) }
    }

    private fun isShortCartoonNoise(item: SupabaseCatalogItem): Boolean {
        return shortCartoonNoiseRegex.containsMatchIn("${item.title} ${item.archiveId} ${item.streamUrl}")
    }

    private fun isDisneyOrPixarItem(item: SupabaseCatalogItem): Boolean {
        if (item.genres.any {
                it.equals("Disney i Pixar klasici", ignoreCase = true) ||
                    it.equals("Disney kratki crtići", ignoreCase = true)
            }
        ) {
            return true
        }
        // Za filmove s TMDB ID-em oslanjamo se na stvarni studijski žanr iz baze (ne na labave podnizove riječi)
        if (item.tmdbId > 0) return false
        val blob = "${item.title} ${item.archiveId}".lowercase()
        return disneyPixarKeywords.any { blob.contains(it) }
    }

    private fun isExYuItem(item: SupabaseCatalogItem): Boolean {
        val titleLower = item.title.trim().lowercase()
        val blob = "${item.title} ${item.archiveId}".lowercase()
        if (nonExYuFalsePositivesRegex.containsMatchIn(blob)) return false
        if (isAnimatedItem(item)) {
            return exYuFeatureAnimatedKeywords.any { blob.contains(it) }
        }
        if (item.genres.any { it.lowercase() in exYuGenreNames }) return true
        return exYuKeywords.any { blob.contains(it) } || exYuExactWordRegex.containsMatchIn(titleLower)
    }

    private fun isExYuFeatureAnimatedItem(item: SupabaseCatalogItem): Boolean {
        if (item.mediaType == "series") return false
        val blob = "${item.title} ${item.archiveId}".lowercase()
        val isShortGenre = item.genres.any {
            it.equals("Klasični crtići", ignoreCase = true) ||
                it.equals("Disney kratki crtići", ignoreCase = true)
        }
        if (isShortGenre) return false
        if (item.tmdbRuntime in 1..54 || item.archiveRuntime in 1..54) return false
        return exYuFeatureAnimatedKeywords.any { blob.contains(it) }
    }

    private fun computeQualityTier(item: SupabaseCatalogItem): Int {
        val blob = "${item.archiveId} ${item.streamUrl} ${item.title}".lowercase()
        return when {
            hdWidescreenQualityRegex.containsMatchIn(blob) -> 2
            lowVhsQualityRegex.containsMatchIn(blob) -> 0
            else -> 1
        }
    }

    private val top10NoisePenaltyRegex = Regex(
        "(?i)\\b(fat\\s+burner|fitness|workout|aerobics|yoga|diet\\s+and|tv\\s+burp|sing-?alongs?|" +
            "sesame\\s+street|fraggle\\s+rock|thomas\\s*&\\s*friends|my\\s+little\\s+pony\\s+live|" +
            "tv\\s+globinho|live!|the\\s+world'?s\\s+biggest|classic\\s+collection|limited\\s+gold|" +
            "enchanted\\s+tales|behind\\s+the\\s+scenes|making\\s+of|documentary|special|episode|season|" +
            "lemonade|goldenrod|meet\\s+the\\s+wild|wizards\\s+of\\s+waverly|tri\\s+musketira|mouse|zamjena)\\b"
    )

    private fun isStrictTop10Eligible(
        item: SupabaseCatalogItem,
        minYear: Int = 1995,
        minPopularity: Double = 1200.0,
        minRating: Double = 7.0
    ): Boolean {
        if (item.tmdbId <= 0 || item.rating < minRating) return false
        if (!isAllowedRegionAndLanguage(item)) return false
        if (top10NoisePenaltyRegex.containsMatchIn(item.title)) return false
        if (christmasFamilyRegex.containsMatchIn("${item.title} ${item.archiveId}")) return false

        if (isExYuItem(item)) {
            return item.releaseYear == 0 || item.releaseYear >= (minYear - 10)
        }

        if (item.releaseYear in 1 until minYear) return false
        return item.popularityScore >= minPopularity
    }

    private fun computeConcertPriorityScore(item: SupabaseCatalogItem): Double {
        val blob = "${item.title} ${item.archiveId} ${item.streamUrl}".lowercase()
        val eligible = isAllowedRegionAndLanguage(item) && item.tmdbId > 0 && item.rating >= 6.8
        var score = item.rating * 1000.0 + item.popularityScore.coerceIn(0.0, 2500.0)

        if (item.isFeatured) score += 350.0
        if (officialConcertMarkersRegex.containsMatchIn(blob)) score += 600.0
        if (iconicConcertArtists.any { blob.contains(it) }) score += 800.0
        if (!eligible) score -= 20000.0

        score += when (computeQualityTier(item)) {
            2 -> 250.0
            0 -> -1500.0
            else -> 0.0
        }

        if (bootlegConcertPenaltyRegex.containsMatchIn(blob)) {
            score -= 5000.0
        }

        return score
    }

    private fun rankConcertItems(items: List<SupabaseCatalogItem>): List<SupabaseCatalogItem> {
        if (items.isEmpty()) return emptyList()
        val daySeed = System.currentTimeMillis() / 86_400_000L
        val eligiblePool = items.filter { isAllowedRegionAndLanguage(it) && it.tmdbId > 0 && it.rating >= 6.8 && !top10NoisePenaltyRegex.containsMatchIn(it.title) }
        val pool = if (eligiblePool.size >= 10) eligiblePool else items.filter { isAllowedRegionAndLanguage(it) }.ifEmpty { items }

        val scored = pool.map { item ->
            var h = (item.tmdbId.toLong() * 6364136223846793005L) xor
                (item.archiveId.hashCode().toLong() * 1442695040888963407L) xor
                (daySeed * 2654435761L)
            h = (h xor (h ushr 33)) * -49064778989728563L
            val unit = ((h ushr 11).toDouble() / (1L shl 53).toDouble())
            val effectiveRating = item.rating + (unit * 0.45)
            item to (computeConcertPriorityScore(item) + (effectiveRating * 1000.0))
        }.sortedWith(
            compareByDescending<Pair<SupabaseCatalogItem, Double>> { it.second }
                .thenByDescending { it.first.rating }
        ).map { it.first }

        val concertGenreBuckets = listOf("Rock i Metal", "Pop glazba", "Klasika i Jazz")
        val picked = ArrayList<SupabaseCatalogItem>(scored.size)
        val usedIds = HashSet<String>()

        for (round in 0 until 4) {
            for (gName in concertGenreBuckets) {
                val candidate = scored.firstOrNull { item ->
                    item.archiveId !in usedIds && item.genres.any { it.equals(gName, ignoreCase = true) }
                }
                if (candidate != null) {
                    usedIds.add(candidate.archiveId)
                    picked.add(candidate)
                }
            }
        }
        for (item in scored) {
            if (usedIds.add(item.archiveId)) {
                picked.add(item)
            }
        }
        return picked
    }

    private fun rankConcertGenreItems(items: List<SupabaseCatalogItem>): List<SupabaseCatalogItem> {
        if (items.isEmpty()) return emptyList()
        return items
            .filter { !nonLatinTitleRegex.containsMatchIn(it.title) }
            .sortedWith(
                compareByDescending<SupabaseCatalogItem> { item ->
                    val blob = "${item.title} ${item.archiveId}".lowercase()
                    var s = item.popularityScore.coerceIn(0.0, 5000.0) + (item.rating * 600.0)
                    if (iconicConcertArtists.any { blob.contains(it) }) s += 1500.0
                    if (officialConcertMarkersRegex.containsMatchIn(blob)) s += 800.0
                    if (item.posterUrl.isNotBlank() && !item.posterUrl.contains("archive.org/services/img/")) s += 400.0
                    if (bootlegConcertPenaltyRegex.containsMatchIn(blob)) s -= 3000.0
                    s
                }.thenByDescending { it.popularityScore }
            )
    }

    private fun rankTop10Items(
        items: List<SupabaseCatalogItem>,
        minRating: Double = 7.0,
        minYear: Int = 1995,
        minPopularity: Double = 1200.0
    ): List<SupabaseCatalogItem> {
        if (items.isEmpty()) return emptyList()
        val daySeed = System.currentTimeMillis() / 86_400_000L

        fun recentHitDailyScore(item: SupabaseCatalogItem): Double {
            var h = (item.tmdbId.toLong() * 6364136223846793005L) xor
                (item.archiveId.hashCode().toLong() * 1442695040888963407L) xor
                (daySeed * 2654435761L)
            h = (h xor (h ushr 33)) * -49064778989728563L
            h = (h xor (h ushr 33)) * -4265267296055464877L
            h = h xor (h ushr 33)
            val unit = ((h ushr 11).toDouble() / (1L shl 53).toDouble()) // 0.0 .. 1.0

            val recencyBoost = when {
                item.releaseYear >= 2021 -> 0.85
                item.releaseYear >= 2015 -> 0.60
                item.releaseYear >= 2005 -> 0.35
                item.releaseYear >= 1995 -> 0.15
                else -> 0.0
            }
            val popBoost = (item.popularityScore.coerceIn(0.0, 5000.0) / 5000.0) * 0.55
            // Dnevna rotacija (do 0.90 boda) rotira najnovije hitove i najbolje naslove zadnjih 30 godina
            return item.rating + recencyBoost + popBoost + (unit * 0.90)
        }

        val strictPool = items.filter {
            isStrictTop10Eligible(it, minYear = minYear, minPopularity = minPopularity, minRating = minRating)
        }
        val pool = when {
            strictPool.size >= 10 -> strictPool
            items.count {
                isStrictTop10Eligible(it, minYear = minYear - 5, minPopularity = minPopularity * 0.6, minRating = 6.8)
            } >= 10 -> items.filter {
                isStrictTop10Eligible(it, minYear = minYear - 5, minPopularity = minPopularity * 0.6, minRating = 6.8)
            }
            else -> items.filter {
                isAllowedRegionAndLanguage(it) && it.tmdbId > 0 && it.rating >= 6.8 && it.popularityScore >= 400.0
            }.ifEmpty { items.filter { isAllowedRegionAndLanguage(it) && it.tmdbId > 0 && it.rating > 0.0 } }
        }

        val rankedAll = pool
            .map { it to recentHitDailyScore(it) }
            .sortedWith(
                compareByDescending<Pair<SupabaseCatalogItem, Double>> { it.second }
                    .thenByDescending { it.first.popularityScore }
                    .thenByDescending { it.first.rating }
            )
            .map { it.first }

        // Raspodjela iz svakog žanra pomalo (round-robin) za raznolik Top 10 svaki dan
        val genreGroups = LinkedHashMap<String, MutableList<SupabaseCatalogItem>>()
        for (item in rankedAll) {
            val primaryGenre = item.genres.firstOrNull { g ->
                g.isNotBlank() &&
                    !g.equals("Klasici i Najgledanije", ignoreCase = true) &&
                    !g.equals("Vremeplov", ignoreCase = true) &&
                    !g.startsWith("Top 10", ignoreCase = true)
            } ?: "Ostalo"
            genreGroups.getOrPut(primaryGenre) { ArrayList() }.add(item)
        }

        val result = ArrayList<SupabaseCatalogItem>(rankedAll.size)
        val usedIds = HashSet<String>(rankedAll.size)
        var addedInRound = true
        while (addedInRound && result.size < 25) {
            addedInRound = false
            for ((_, groupList) in genreGroups) {
                val nextItem = groupList.firstOrNull { it.archiveId !in usedIds }
                if (nextItem != null) {
                    usedIds.add(nextItem.archiveId)
                    result.add(nextItem)
                    addedInRound = true
                    if (result.size >= 25) break
                }
            }
        }

        for (item in rankedAll) {
            if (result.size >= 25) break
            if (usedIds.add(item.archiveId)) {
                result.add(item)
            }
        }
        return result
    }
    private fun deduplicateCatalogItems(items: List<SupabaseCatalogItem>): List<SupabaseCatalogItem> {
        val seenTitleYears = HashSet<String>(items.size)
        val seenTmdbTokens = HashSet<String>(items.size / 2)
        val result = ArrayList<SupabaseCatalogItem>(items.size)
        for (item in items) {
            val tmdbPart = item.archiveId.substringAfter(",tmdb-", "").trim()
            if (tmdbPart.isNotEmpty() && !seenTmdbTokens.add(tmdbPart)) {
                continue
            }
            val cleanTitle = yearParenRegex.replace(item.title.lowercase(), "")
                .replace(nonAlnumTitleRegex, "")
            val titleKey = "${item.mediaType}:${cleanTitle}_${item.releaseYear}"
            if (seenTitleYears.add(titleKey)) {
                result.add(item)
            }
        }
        return result
    }

    private fun loadHomeSliceFromSqlite(): CatalogSnapshot {
        val store = SupabaseRepository.getStore()
        if (store == null) {
            return CatalogSnapshot(
                sourceItemsRef = emptyList(),
                deduplicatedAll = emptyList(),
                adultMovies = emptyList(),
                liveActionMovies = emptyList(),
                animatedMoviesAndShorts = emptyList(),
                liveActionSeries = emptyList(),
                animatedSeries = emptyList(),
                concerts = emptyList()
            )
        }
        val liveMovies = store.queryCatalog(
            whereClause = "media_type = 'movie' AND is_adult = 0 AND is_animated = 0",
            orderBy = "display_score DESC",
            limit = 450
        )
        val animMovies = store.queryCatalog(
            whereClause = "media_type = 'movie' AND is_adult = 0 AND is_animated = 1",
            orderBy = "display_score DESC",
            limit = 220
        )
        val liveSeries = store.queryCatalog(
            whereClause = "media_type = 'series' AND is_adult = 0 AND is_animated = 0",
            orderBy = "display_score DESC",
            limit = 220
        )
        val animSeries = store.queryCatalog(
            whereClause = "media_type = 'series' AND is_adult = 0 AND is_animated = 1",
            orderBy = "display_score DESC",
            limit = 120
        )
        val concerts = store.queryCatalog(
            whereClause = "media_type = 'concert'",
            orderBy = "display_score DESC",
            limit = 160
        )
        return CatalogSnapshot(
            sourceItemsRef = emptyList(),
            deduplicatedAll = emptyList(),
            adultMovies = emptyList(),
            liveActionMovies = liveMovies,
            animatedMoviesAndShorts = animMovies,
            liveActionSeries = liveSeries,
            animatedSeries = animSeries,
            concerts = concerts
        )
    }

    private fun getOrBuildCatalogSnapshot(): CatalogSnapshot {
        val existing = cachedSnapshot
        if (existing != null && existing.liveActionMovies.isNotEmpty()) {
            return existing
        }
        val snap = loadHomeSliceFromSqlite()
        cachedSnapshot = snap
        return snap
    }

    private suspend fun loadAllContent() {
        val hasCachedCatalog = SupabaseRepository.getTotalCatalogCount() > 0
        if (hasCachedCatalog) {
            if (SupabaseRepository.isHomeLiteLoadedOnly && SupabaseRepository.hasFullDiskCache()) {
                withContext(Dispatchers.IO) {
                    SupabaseRepository.loadFullDiskCacheInBackground()
                }
                clearGenreLru()
            }
            _isLoading.value = false
            cachedSnapshot = null
            rebuildCategoriesFromSupabase(fastBootMoviesFirst = false)
        } else {
            if (_movieCategories.value.isEmpty()) {
                _isLoading.value = true
            }
            val fastHomeOk = withContext(Dispatchers.IO) {
                SupabaseRepository.tryFastBootHomeMirror()
            }
            if (fastHomeOk && SupabaseRepository.getTotalCatalogCount() > 0) {
                cachedSnapshot = null
                rebuildCategoriesFromSupabase(fastBootMoviesFirst = true)
                _isLoading.value = false
            }
        }

        // Tiha sinkronizacija R2 paketa u SQLite na disku (bez rušenja aktivnog UI-ja ili playera)
        try {
            val hadCategoriesAlready = _movieCategories.value.isNotEmpty()
            val ok = SupabaseRepository.syncFromSupabase()
            if (!ok && SupabaseRepository.getTotalCatalogCount() == 0) {
                delay(800L)
                SupabaseRepository.syncFromSupabase()
            }
            if (SupabaseRepository.getTotalCatalogCount() > 0) {
                clearGenreLru()
                if (!hadCategoriesAlready) {
                    _loadingStatusMessage.value = "Priprema kategorija..."
                    cachedSnapshot = null
                    rebuildCategoriesFromSupabase(fastBootMoviesFirst = false)
                }
            }
        } catch (e: Exception) {
            e.printStackTrace()
        } finally {
            _isLoading.value = false
        }
    }

    private suspend fun rebuildCategoriesFromSupabase(fastBootMoviesFirst: Boolean = false) = withContext(Dispatchers.Default) {
        val snap = getOrBuildCatalogSnapshot()
        val sbAuthors = SupabaseRepository.getAuthors()
        val sbFranchises = SupabaseRepository.getFranchises()

        val mergedAuthorPhotos = fallbackAuthorImages.toMutableMap()
        for (a in sbAuthors) {
            if (a.photoUrl.isNotBlank()) {
                mergedAuthorPhotos[a.name] = a.photoUrl
            }
        }
        staticAuthorImages = mergedAuthorPhotos

        val franchisePhotoMap = HashMap<String, String>(sbFranchises.size)
        for (f in sbFranchises) {
            val img = f.posterUrl.ifBlank { f.backdropUrl }
            if (img.isNotBlank()) {
                franchisePhotoMap[f.name] = img
            }
        }
        staticFranchiseImages = franchisePhotoMap

        val liveActionMovies = snap.liveActionMovies
        val animatedMoviesAndShorts = snap.animatedMoviesAndShorts
        val liveActionSeries = snap.liveActionSeries
        val animatedSeries = snap.animatedSeries
        val concerts = snap.concerts

        val authorList = if (sbAuthors.isNotEmpty()) {
            sbAuthors.map { ArchiveMovie(identifier = "AUTHOR|${it.name}", title = it.name) }
        } else {
            exactAuthorOrder.map { ArchiveMovie(identifier = "AUTHOR|$it", title = it) }
        }

        val franchiseList = sbFranchises.map {
            ArchiveMovie(
                identifier = "FRANCHISE|${it.name}",
                title = it.name,
                description = it.descriptionHr.takeIf { d -> d.isNotBlank() }
            )
        }

        if (_selectedGenre.value?.isAuthorCollection == true) {
            _genreMovies.value = authorList.map { RatedMovie(it, "", 0.0) }
            _totalGenreMoviesCount.value = authorList.size
            _totalGenrePages.value = 1
        } else if (_selectedGenre.value?.isFranchiseCollection == true) {
            _genreMovies.value = franchiseList.map { RatedMovie(it, "", 0.0) }
            _totalGenreMoviesCount.value = franchiseList.size
            _totalGenrePages.value = 1
        }

        val usedMovieIdsOnHome = HashSet<String>(60)

        val builtMovieCategories = homeMovieRowDefinitions.mapNotNull { genre ->
            when {
                genre.isAuthorCollection -> if (authorList.isNotEmpty()) genre to authorList else null
                genre.isFranchiseCollection -> if (franchiseList.isNotEmpty()) genre to franchiseList else null
                genre.title == "Top 10 danas" -> {
                    val top10 = rankTop10Items(liveActionMovies, minRating = 7.0, minYear = 1995, minPopularity = 1200.0)
                        .take(10)
                        .map { it.toArchiveMovie() }
                    top10.forEach { usedMovieIdsOnHome.add(it.identifier) }
                    if (top10.isNotEmpty()) genre to top10 else null
                }
                genre.title == "Klasici i Najgledanije" -> {
                    val classics = rankCatalogItemsForDisplay(
                        liveActionMovies.filter { it.archiveId !in usedMovieIdsOnHome && !isExYuItem(it) && isAllowedRegionAndLanguage(it) && (it.releaseYear == 0 || it.releaseYear >= 1970 || isTimelessPre1970Blockbuster(it)) }
                    )
                        .take(20)
                        .map { it.toArchiveMovie() }
                    classics.forEach { usedMovieIdsOnHome.add(it.identifier) }
                    if (classics.isNotEmpty()) genre to classics else null
                }
                genre.title == "Ex-Yu klasici" -> {
                    val store = SupabaseRepository.getStore()
                    val exYuPool = store?.queryCatalog(
                        whereClause = "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND is_ex_yu = 1",
                        orderBy = "rating DESC, popularity_score DESC",
                        limit = 25
                    ) ?: liveActionMovies.filter { isExYuItem(it) }
                    val exYuMovies = exYuPool
                        .sortedWith(
                            compareByDescending<SupabaseCatalogItem> { it.rating }
                                .thenByDescending { it.popularityScore }
                        )
                        .take(20)
                        .map { it.toArchiveMovie() }
                    if (exYuMovies.isNotEmpty()) genre to exYuMovies else null
                }
                else -> null
            }
        }

        if (builtMovieCategories.isNotEmpty()) {
            _movieCategories.value = builtMovieCategories
            if (fastBootMoviesFirst) {
                refreshHeroItems(snap, _favoriteMovies.value, builtMovieCategories, _seriesCategories.value, _concertCategories.value)
                _isLoading.value = false
            }
        }

        coroutineScope {
            val animDeferred = async {
                val store = SupabaseRepository.getStore()
                val shortCartoons = store?.queryCatalog(
                    whereClause = "media_type = 'movie' AND is_adult = 0 AND is_short_cartoon = 1",
                    orderBy = "rating DESC, popularity_score DESC",
                    limit = 60
                ) ?: animatedMoviesAndShorts.filter { it.genres.any { g -> g.equals("Klasični crtići", true) || g.equals("Disney kratki crtići", true) } }

                val featureAnimations = store?.queryCatalog(
                    whereClause = "media_type = 'movie' AND is_adult = 0 AND is_animated = 1 AND is_short_cartoon = 0",
                    orderBy = "display_score DESC",
                    limit = 160
                ) ?: animatedMoviesAndShorts.filter { it.genres.none { g -> g.equals("Klasični crtići", true) || g.equals("Disney kratki crtići", true) } }

                animationGenreDefinitions.mapNotNull { genre ->
                    when (genre.title) {
                        "Top 10 animiranih" -> {
                            val trueAnimatedPool = featureAnimations.filter { item ->
                                !item.title.equals("Pi", ignoreCase = true) &&
                                    (isDisneyOrPixarItem(item) || item.genres.any { g ->
                                        g.equals("Disney i Pixar klasici", ignoreCase = true) ||
                                            g.equals("Animirani filmovi", ignoreCase = true) ||
                                            g.equals("Ex-Yu crtići", ignoreCase = true)
                                    })
                            }
                            val top10 = rankTop10Items(trueAnimatedPool, minRating = 7.0, minYear = 1995, minPopularity = 900.0).take(10).map { it.toArchiveMovie() }
                            if (top10.isNotEmpty()) genre to top10 else null
                        }
                        "Disney i Pixar klasici" -> {
                            val disney = featureAnimations.filter { isDisneyOrPixarItem(it) }
                                .sortedWith(
                                    compareByDescending<SupabaseCatalogItem> { it.rating }
                                        .thenByDescending { it.popularityScore }
                                ).take(20).map { it.toArchiveMovie() }
                            if (disney.isNotEmpty()) genre to disney else null
                        }
                        "Disney kratki crtići" -> {
                            val disneyShorts = shortCartoons.filter { item ->
                                item.genres.any { g -> g.equals("Disney kratki crtići", ignoreCase = true) } || isDisneyOrPixarItem(item)
                            }.sortedWith(
                                compareByDescending<SupabaseCatalogItem> { it.rating }.thenByDescending { it.popularityScore }
                            ).take(20).map { it.toArchiveMovie() }
                            if (disneyShorts.isNotEmpty()) genre to disneyShorts else null
                        }
                        "Animirani filmovi" -> {
                            val otherAnim = rankCatalogItemsForDisplay(featureAnimations.filter { !isDisneyOrPixarItem(it) })
                                .take(20).map { it.toArchiveMovie() }
                            if (otherAnim.isNotEmpty()) genre to otherAnim else null
                        }
                        "Klasični crtići" -> {
                            val shorts = shortCartoons.sortedWith(
                                compareByDescending<SupabaseCatalogItem> { it.rating }
                                    .thenByDescending { it.popularityScore }
                            ).take(20).map { it.toArchiveMovie() }
                            if (shorts.isNotEmpty()) genre to shorts else null
                        }
                        "Ex-Yu crtići" -> {
                            val exYuAnim = featureAnimations.filter { isExYuFeatureAnimatedItem(it) }
                                .sortedWith(
                                    compareByDescending<SupabaseCatalogItem> { it.rating }
                                        .thenByDescending { it.popularityScore }
                                ).take(20).map { it.toArchiveMovie() }
                            if (exYuAnim.isNotEmpty()) genre to exYuAnim else null
                        }
                        "Animirane serije" -> {
                            val animSer = rankCatalogItemsForDisplay(animatedSeries)
                                .take(20).map { it.toArchiveMovie() }
                            if (animSer.isNotEmpty()) genre to animSer else null
                        }
                        else -> null
                    }
                }
            }

            val seriesDeferred = async {
                seriesGenreDefinitions.mapNotNull { genre ->
                    when {
                        genre.title.startsWith("Top 10") -> {
                            val top10 = rankTop10Items(liveActionSeries, minRating = 7.2, minYear = 1980, minPopularity = 800.0).take(10).map { it.toArchiveMovie() }
                            if (top10.isNotEmpty()) genre to top10 else null
                        }
                        genre.title == "Ex-Yu serije" -> {
                            val exYuSer = liveActionSeries.filter { isExYuItem(it) }
                                .sortedWith(
                                    compareByDescending<SupabaseCatalogItem> { it.rating }
                                        .thenByDescending { it.popularityScore }
                                ).take(20).map { it.toArchiveMovie() }
                            if (exYuSer.isNotEmpty()) genre to exYuSer else null
                        }
                        else -> {
                            val matching = rankCatalogItemsForDisplay(
                                liveActionSeries.filter { item ->
                                    item.genres.any { it.equals(genre.title, ignoreCase = true) }
                                }
                            ).take(20).map { it.toArchiveMovie() }
                            if (matching.isNotEmpty()) genre to matching else null
                        }
                    }
                }
            }

            val concertsDeferred = async {
                val rankedTop10Concerts = rankConcertItems(concerts)
                concertGenreDefinitions.mapNotNull { genre ->
                    if (genre.title.startsWith("Top 10")) {
                        val top10 = rankedTop10Concerts.take(10).map { it.toArchiveMovie() }
                        if (top10.isNotEmpty()) genre to top10 else null
                    } else {
                        val matching = rankConcertGenreItems(
                            concerts.filter { item ->
                                item.genres.any { it.equals(genre.title, ignoreCase = true) }
                            }
                        ).take(30).map { it.toArchiveMovie() }
                        if (matching.isNotEmpty()) genre to matching else null
                    }
                }
            }

            val builtAnimationCategories = animDeferred.await()
            val builtSeriesCategories = seriesDeferred.await()
            val builtConcertCategories = concertsDeferred.await()

            _animationCategories.value = builtAnimationCategories
            if (builtSeriesCategories.isNotEmpty()) _seriesCategories.value = builtSeriesCategories
            if (builtConcertCategories.isNotEmpty()) _concertCategories.value = builtConcertCategories

            refreshHeroItems(snap, _favoriteMovies.value, builtMovieCategories, builtSeriesCategories, builtConcertCategories)
        }
    }

    private fun refreshHeroItems(
        snap: CatalogSnapshot,
        favs: List<ArchiveMovie>,
        movies: List<Pair<GenreOption, List<ArchiveMovie>>>,
        series: List<Pair<GenreOption, List<ArchiveMovie>>>,
        concerts: List<Pair<GenreOption, List<ArchiveMovie>>>
    ) {
        val featuredFromDb = (snap.liveActionMovies + snap.liveActionSeries)
            .filter { it.isFeatured && it.posterUrl.isNotBlank() && !isNonMainstreamRegionalItem(it) }
            .sortedByDescending { it.popularityScore }
            .take(5)
            .map { it.toArchiveMovie() to (it.mediaType == "series") }

        val topM = (movies.firstOrNull { it.first.title.contains("Top 10") }?.second?.take(3) ?: emptyList()).map { it to false }
        val topS = (series.firstOrNull { it.first.title.contains("Top 10") }?.second?.take(2) ?: emptyList()).map { it to true }
        val topC = (concerts.firstOrNull()?.second?.take(1) ?: emptyList()).map { it to false }

        val combined = (featuredFromDb + topM + topS + topC)
            .distinctBy { it.first.identifier }
            .take(8)

        _heroMovies.value = combined
        startHeroCarousel()
    }

    private fun startHeroCarousel() {
        carouselJob?.cancel()
        _activeHeroIndex.value = 0
        carouselJob = viewModelScope.launch {
            while (isActive && _heroMovies.value.isNotEmpty()) {
                delay(8000)
                _activeHeroIndex.value = (_activeHeroIndex.value + 1) % _heroMovies.value.size
            }
        }
    }

    fun updateSearchQuery(query: String) {
        performGlobalSearch(query)
    }

    private fun computeSearchRelevance(
        title: String,
        identifier: String,
        description: String,
        rawQuery: String,
        isFromSupabase: Boolean,
        baseQualityScore: Double
    ): Double {
        val qClean = rawQuery.lowercase().replace(nonSearchCharRegex, " ").replace(multiSpaceRegex, " ").trim()
        val tClean = yearParenRegex.replace(title.lowercase(), "")
            .replace(nonSearchCharRegex, " ")
            .replace(multiSpaceRegex, " ")
            .trim()
        val idClean = identifier.lowercase().replace("_", " ").replace("-", " ")

        var score = baseQualityScore
        if (isFromSupabase) score += 3500.0

        when {
            tClean == qClean -> score += 20000.0
            tClean.startsWith("$qClean ") || tClean.startsWith("$qClean:") -> score += 15000.0
            tClean.startsWith(qClean) -> score += 13000.0
            tClean.contains(" $qClean ") || tClean.endsWith(" $qClean") || tClean.contains(qClean) -> score += 10500.0
            else -> {
                val words = qClean.split(" ").filter { it.length >= 2 }
                if (words.isNotEmpty() && words.all { tClean.contains(it) }) {
                    score += 6500.0
                } else if (idClean.contains(qClean)) {
                    score += 3000.0
                } else if (description.lowercase().contains(qClean)) {
                    score += 1000.0
                }
            }
        }

        val noisePenaltyTerms = listOf("holiday special", "making of", "behind the scenes", "interview", "review", "parody")
        if (noisePenaltyTerms.any { tClean.contains(it) }) {
            score -= 6000.0
        }

        return score
    }

    fun performGlobalSearch(query: String) {
        searchJob?.cancel()
        _currentSearchQuery.value = query
        val trimmed = query.trim()

        if (trimmed.length < 2) {
            _globalSearchResults.value = emptyList()
            _isSearchingGlobal.value = false
            return
        }

        searchJob = viewModelScope.launch {
            delay(250L)
            _isSearchingGlobal.value = true
            try {
                if (SupabaseRepository.isHomeLiteLoadedOnly) {
                    SupabaseRepository.ensureFullCatalogLoaded()
                }
                val qLower = trimmed.lowercase()
                val words = qLower.split(multiSpaceRegex).filter { it.isNotEmpty() }

                val sbMatches = withContext(Dispatchers.IO) {
                    val store = SupabaseRepository.getStore()
                    val adultClause = if (isAdultCategoryUnlocked) "" else " AND is_adult = 0"
                    val rawCandidates = if (store != null) {
                        val likeTerms = ArrayList<String>()
                        val likeArgs = ArrayList<String>()
                        likeTerms.add("title_lower LIKE ?")
                        likeArgs.add("%$qLower%")
                        likeTerms.add("LOWER(archive_id) LIKE ?")
                        likeArgs.add("%$qLower%")
                        if (words.size > 1) {
                            val allWordsExpr = words.joinToString(" AND ") { "title_lower LIKE ?" }
                            likeTerms.add("($allWordsExpr)")
                            words.forEach { w -> likeArgs.add("%$w%") }
                        }
                        store.queryCatalog(
                            whereClause = "(${likeTerms.joinToString(" OR ")})$adultClause",
                            whereArgs = likeArgs.toTypedArray(),
                            orderBy = "display_score DESC",
                            limit = 80
                        )
                    } else {
                        emptyList()
                    }

                    rawCandidates.map { item ->
                        val qualityBonus = when (computeQualityTier(item)) {
                            2 -> 800.0
                            0 -> -800.0
                            else -> 0.0
                        }
                        val rel = computeSearchRelevance(
                            title = item.title,
                            identifier = item.archiveId,
                            description = "",
                            rawQuery = trimmed,
                            isFromSupabase = true,
                            baseQualityScore = item.popularityScore.coerceAtMost(3000.0) + qualityBonus
                        )
                        RatedMovie(
                            movie = item.toArchiveMovie(),
                            rating = if (item.rating > 0.0) String.format("%.1f", item.rating) else "",
                            relevanceScore = rel
                        )
                    }
                }

                val archiveMatches = if (sbMatches.size < 16 && trimmed.length >= 3) {
                    val safePhrase = trimmed.replace("\"", "").trim()
                    val exclusions = "-subject:trailer -subject:teaser -subject:promo -subject:commercial -subject:gameplay -collection:movie_trailers -collection:trailers"
                    val archiveQuery = if (words.size > 1) {
                        "mediatype:movies AND title:\"$safePhrase\" AND $exclusions"
                    } else {
                        "mediatype:movies AND title:$safePhrase* AND $exclusions"
                    }
                    fetchFromArchiveFallback(
                        query = archiveQuery,
                        rows = 50,
                        page = 1,
                        excludeAdult = !isAdultCategoryUnlocked,
                        searchQueryHint = trimmed,
                        enforceFullLength = true
                    )
                } else {
                    emptyList()
                }

                _globalSearchResults.value = (sbMatches + archiveMatches)
                    .sortedByDescending { it.relevanceScore }
                    .distinctBy { it.movie.identifier }
                    .distinctBy { yearParenRegex.replace(it.movie.title.lowercase(), "").trim() }
                    .take(40)
            } catch (e: Exception) {
                e.printStackTrace()
            } finally {
                _isSearchingGlobal.value = false
            }
        }
    }

    fun openGenre(genre: GenreOption) {
        _selectedGenre.value = genre
        if (genre.isTimeMachineCategory) {
            _timeMachineDecade.value = "ALL"
        }
        if (genre.isAdultCategory) {
            AppUpdateManager.set18PlusEnabled(getApplication(), true)
        }
        savedGenreScrollIndex = 0
        savedGenreScrollOffset = 0
        _lastFocusedMovieId.value = null
        _genreMovies.value = emptyList()
        loadGenrePage(1)
    }

    fun loadGenrePage(page: Int) {
        val genre = _selectedGenre.value ?: return
        if (page < 1) return

        genreJob?.cancel()
        genreJob = viewModelScope.launch {
            _currentGenrePage.value = page

            try {
                if (!genre.isAuthorCollection && !genre.isFranchiseCollection &&
                    (SupabaseRepository.isHomeLiteLoadedOnly || SupabaseRepository.getTotalCatalogCount() < 1500)
                ) {
                    if (_genreMovies.value.isEmpty()) {
                        _isGenreLoading.value = true
                    }
                    SupabaseRepository.ensureFullCatalogLoaded()
                }
                if (genre.isAuthorCollection) {
                    val sbAuthors = SupabaseRepository.getAuthors()
                    val list = if (sbAuthors.isNotEmpty()) {
                        sbAuthors.map { RatedMovie(ArchiveMovie("AUTHOR|${it.name}", it.name), "", 0.0) }
                    } else {
                        exactAuthorOrder.map { RatedMovie(ArchiveMovie("AUTHOR|$it", it), "", 0.0) }
                    }
                    _genreMovies.value = list
                    _totalGenreMoviesCount.value = list.size
                    _totalGenrePages.value = 1
                    _isGenreLoading.value = false
                    return@launch
                }

                if (genre.isFranchiseCollection) {
                    val sbFranchises = SupabaseRepository.getFranchises()
                    val list = sbFranchises.map {
                        RatedMovie(
                            ArchiveMovie(
                                identifier = "FRANCHISE|${it.name}",
                                title = it.name,
                                description = it.descriptionHr.takeIf { d -> d.isNotBlank() }
                            ),
                            "",
                            0.0
                        )
                    }
                    _genreMovies.value = list
                    _totalGenreMoviesCount.value = list.size
                    _totalGenrePages.value = 1
                    _isGenreLoading.value = false
                    return@launch
                }

                if (genre.isAdultCategory) {
                    val subMode = _adultSubFilter.value
                    val isHardMode = subMode == "HARD"
                    val adultTargetKey = "ADULT_${subMode}_${SupabaseRepository.catalogVersionCounter}"

                    val cachedAdultList = getGenreFromLru(adultTargetKey)
                    val combinedAdult = if (!cachedAdultList.isNullOrEmpty()) {
                        cachedAdultList
                    } else {
                        if (_genreMovies.value.isEmpty()) {
                            _isGenreLoading.value = true
                        }
                        val sbAdultRated = withContext(Dispatchers.IO) {
                            val adultItems = SupabaseRepository.getStore()?.queryCatalog(
                                whereClause = "media_type = 'movie' AND is_adult = 1",
                                orderBy = "rating DESC, popularity_score DESC",
                                limit = 500
                            ).orEmpty()
                            adultItems
                                .filter { item ->
                                    if (isHardMode) !isSoftAdultItem(item) else isSoftAdultItem(item)
                                }
                                .map { item ->
                                    RatedMovie(
                                        movie = item.toArchiveMovie(),
                                        rating = if (item.rating > 0.0) String.format("%.1f", item.rating) else "",
                                        relevanceScore = item.popularityScore + 2000.0
                                    )
                                }
                        }

                        val archiveQuery = if (isHardMode) {
                            "mediatype:movies AND (collection:(adultvhs OR mensmagazines_post70s) OR subject:(xxx OR hardcore OR \"vintage porn\" OR porno) OR creator:(\"alpha france\" OR \"dorcel\" OR \"private\" OR \"mario salieri\")) AND -subject:gay AND -subject:\"gay porn\" AND -subject:\"gay men\" AND -subject:twink"
                        } else {
                            "mediatype:movies AND (subject:(erotica OR \"erotic thriller\" OR \"erotic comedy\" OR \"erotic drama\") OR creator:(\"tinto brass\" OR \"zalman king\" OR \"just jaeckin\" OR \"jess franco\")) AND -subject:gay AND -subject:\"gay porn\" AND -subject:\"gay men\""
                        }

                        val archiveAdult = fetchFromArchiveFallback(
                            query = archiveQuery,
                            rows = 80,
                            page = 1,
                            excludeAdult = false,
                            isAdultCategory = true
                        ).filter { rm ->
                            val blob = "${rm.movie.title} ${rm.movie.identifier}".lowercase()
                            if (nonMainstreamRegionalRegex.containsMatchIn(blob)) return@filter false
                            val looksSoft = softEroticKeywords.any { blob.contains(it) }
                            val looksHard = hardcoreXxxKeywords.any { blob.contains(it) }
                            if (isHardMode) !looksSoft else (looksSoft || !looksHard)
                        }

                        val merged = (sbAdultRated + archiveAdult)
                            .distinctBy { it.movie.identifier }
                            .distinctBy { yearParenRegex.replace(it.movie.title.lowercase(), "").trim() }

                        if (merged.isNotEmpty()) {
                            putGenreToLru(adultTargetKey, merged)
                        }
                        merged
                    }

                    val total = combinedAdult.size
                    val pages = ceil(total.toDouble() / pageSize.toDouble()).toInt().coerceAtLeast(1)
                    val safePage = page.coerceIn(1, pages)
                    val fromIdx = ((safePage - 1) * pageSize).coerceAtMost(total)
                    val toIdx = (fromIdx + pageSize).coerceAtMost(total)

                    _currentGenrePage.value = safePage
                    _genreMovies.value = if (total > 0) combinedAdult.subList(fromIdx, toIdx) else emptyList()
                    _totalGenreMoviesCount.value = total
                    _totalGenrePages.value = pages

                    if (combinedAdult.isNotEmpty()) {
                        unlockedAdultMovies = combinedAdult.map { it.movie }.take(20)
                    }
                    return@launch
                }

                // O(1) SQLite paginacija direktno s diska (troši ~0 MB RAM-a i otvara Komediju/Dramu za < 5ms!)
                val store = SupabaseRepository.getStore()
                val sqliteSpec = if (store != null && !genre.title.startsWith("Top 10")) {
                    buildSqliteGenreQuerySpec(genre)
                } else {
                    null
                }

                if (sqliteSpec != null && store != null) {
                    val (whereSql, argsArr, orderSql) = sqliteSpec
                    val (totalCount, pageSlice) = withContext(Dispatchers.IO) {
                        val cnt = store.countCatalog(whereSql, argsArr)
                        val pagesCalc = ceil(cnt.toDouble() / pageSize.toDouble()).toInt().coerceAtLeast(1)
                        val safeP = page.coerceIn(1, pagesCalc)
                        val off = (safeP - 1) * pageSize
                        val rowsSlice = if (cnt > 0) {
                            store.queryCatalog(whereSql, argsArr, orderSql, limit = pageSize, offset = off)
                        } else {
                            emptyList()
                        }
                        cnt to (safeP to rowsSlice.map { item ->
                            RatedMovie(
                                movie = item.toArchiveMovie(),
                                rating = if (item.rating > 0.0) String.format("%.1f", item.rating) else "",
                                relevanceScore = item.popularityScore
                            )
                        })
                    }

                    if (totalCount > 0) {
                        val (safePage, ratedPage) = pageSlice
                        val pages = ceil(totalCount.toDouble() / pageSize.toDouble()).toInt().coerceAtLeast(1)
                        _currentGenrePage.value = safePage
                        _genreMovies.value = ratedPage
                        _totalGenreMoviesCount.value = totalCount
                        _totalGenrePages.value = pages
                        return@launch
                    }
                }

                val decadeSuffix = if (genre.isTimeMachineCategory) "_${_timeMachineDecade.value}" else ""
                val catalogSizeTag = SupabaseRepository.catalogVersionCounter
                val targetKey = "${genre.title}_${genre.isSeriesCategory}_${genre.isAnimationCategory}_${genre.isConcertCategory}${decadeSuffix}_$catalogSizeTag"
                val cachedList = getGenreFromLru(targetKey)
                val allRated = if (!cachedList.isNullOrEmpty()) {
                    cachedList
                } else {
                    if (_genreMovies.value.isEmpty()) {
                        _isGenreLoading.value = true
                    }
                    withContext(Dispatchers.IO) {
                        val matches = findSupabaseItemsForGenre(genre)
                        val mapped = matches.map { item ->
                            RatedMovie(
                                movie = item.toArchiveMovie(),
                                rating = if (item.rating > 0.0) String.format("%.1f", item.rating) else "",
                                relevanceScore = item.popularityScore
                            )
                        }
                        if (mapped.isNotEmpty()) {
                            putGenreToLru(targetKey, mapped)
                        }
                        mapped
                    }
                }

                if (allRated.isNotEmpty()) {
                    val isTop10 = genre.title.startsWith("Top 10")
                    if (isTop10) {
                        _genreMovies.value = allRated.take(10)
                        _totalGenreMoviesCount.value = 10
                        _totalGenrePages.value = 1
                    } else {
                        val total = allRated.size
                        val pages = ceil(total.toDouble() / pageSize.toDouble()).toInt().coerceAtLeast(1)
                        val safePage = page.coerceIn(1, pages)
                        val fromIdx = ((safePage - 1) * pageSize).coerceAtMost(total)
                        val toIdx = (fromIdx + pageSize).coerceAtMost(total)

                        _currentGenrePage.value = safePage
                        _genreMovies.value = allRated.subList(fromIdx, toIdx)
                        _totalGenreMoviesCount.value = total
                        _totalGenrePages.value = pages
                    }
                } else {
                    _isGenreLoading.value = true
                    val results = fetchFromArchiveFallback(
                        query = genre.query,
                        rows = 80,
                        page = page,
                        excludeAdult = true,
                        isAdultCategory = false
                    )
                    _genreMovies.value = results.take(pageSize)
                    _totalGenreMoviesCount.value = results.size
                    _totalGenrePages.value = if (results.size >= pageSize) page + 1 else page
                }
            } catch (e: Exception) {
                e.printStackTrace()
            } finally {
                _isGenreLoading.value = false
            }
        }
    }

    private fun buildSqliteGenreQuerySpec(genre: GenreOption): Triple<String, Array<String>, String>? {
        if (genre.isAnimationCategory) {
            return when (genre.title) {
                "Disney i Pixar klasici" -> Triple(
                    "media_type = 'movie' AND is_adult = 0 AND is_animated = 1 AND is_short_cartoon = 0 AND is_disney = 1",
                    emptyArray(),
                    "rating DESC, popularity_score DESC"
                )
                "Disney kratki crtići" -> Triple(
                    "media_type = 'movie' AND is_adult = 0 AND is_short_cartoon = 1 AND (genres_pipe LIKE '%|Disney kratki crtići|%' OR is_disney = 1)",
                    emptyArray(),
                    "rating DESC, popularity_score DESC"
                )
                "Animirani filmovi" -> Triple(
                    "media_type = 'movie' AND is_adult = 0 AND is_animated = 1 AND is_short_cartoon = 0 AND is_disney = 0",
                    emptyArray(),
                    "display_score DESC, release_year DESC"
                )
                "Klasični crtići" -> Triple(
                    "media_type = 'movie' AND is_adult = 0 AND is_short_cartoon = 1",
                    emptyArray(),
                    "rating DESC, popularity_score DESC"
                )
                "Ex-Yu crtići" -> Triple(
                    "media_type = 'movie' AND is_adult = 0 AND is_animated = 1 AND is_short_cartoon = 0 AND is_ex_yu = 1",
                    emptyArray(),
                    "rating DESC, popularity_score DESC"
                )
                "Animirane serije" -> Triple(
                    "media_type = 'series' AND is_adult = 0 AND is_animated = 1",
                    emptyArray(),
                    "display_score DESC, release_year DESC"
                )
                else -> null
            }
        }

        if (genre.isConcertCategory) {
            return Triple(
                "media_type = 'concert' AND genres_pipe LIKE ?",
                arrayOf("%|${genre.title}|%"),
                "popularity_score DESC, rating DESC"
            )
        }

        if (genre.isSeriesCategory) {
            return if (genre.title == "Ex-Yu serije") {
                Triple(
                    "media_type = 'series' AND is_adult = 0 AND is_animated = 0 AND is_ex_yu = 1",
                    emptyArray(),
                    "popularity_score DESC, rating DESC"
                )
            } else {
                Triple(
                    "media_type = 'series' AND is_adult = 0 AND is_animated = 0 AND genres_pipe LIKE ?",
                    arrayOf("%|${genre.title}|%"),
                    "display_score DESC, release_year DESC"
                )
            }
        }

        if (genre.isTimeMachineCategory) {
            val dec = _timeMachineDecade.value
            val decClause = when (dec) {
                "60-e" -> " AND (genres_pipe LIKE '%|60-e|%' OR release_year BETWEEN 1960 AND 1969)"
                "50-e" -> " AND (genres_pipe LIKE '%|50-e|%' OR release_year BETWEEN 1950 AND 1959)"
                "40-e" -> " AND (genres_pipe LIKE '%|40-e|%' OR release_year BETWEEN 1940 AND 1949)"
                "30-e" -> " AND (genres_pipe LIKE '%|30-e|%' OR release_year BETWEEN 1930 AND 1939)"
                "SILENT" -> " AND (genres_pipe LIKE '%|Nijemi film|%' OR release_year BETWEEN 1890 AND 1929)"
                else -> ""
            }
            return Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND (genres_pipe LIKE '%|Vremeplov|%' OR release_year BETWEEN 1890 AND 1969)$decClause",
                emptyArray(),
                "display_score DESC, release_year DESC"
            )
        }

        return when (genre.title) {
            "Klasici i Najgledanije" -> Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND is_allowed_region = 1 AND (release_year = 0 OR release_year >= 1970 OR (tmdb_id > 0 AND rating >= 7.8 AND popularity_score >= 2500.0))",
                emptyArray(),
                "display_score DESC, release_year DESC"
            )
            "Božićni" -> Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_short_cartoon = 0 AND is_christmas = 1 AND genres_pipe NOT LIKE '%|Horor|%'",
                emptyArray(),
                "display_score DESC, release_year DESC"
            )
            "Ex-Yu klasici" -> Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND is_ex_yu = 1",
                emptyArray(),
                "popularity_score DESC, rating DESC"
            )
            "Povijesni" -> Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND genres_pipe LIKE '%|Povijesni|%'",
                emptyArray(),
                "rating DESC, popularity_score DESC"
            )
            else -> Triple(
                "media_type = 'movie' AND is_adult = 0 AND is_animated = 0 AND is_allowed_region = 1 AND genres_pipe LIKE ? AND (release_year = 0 OR release_year >= 1970 OR (tmdb_id > 0 AND rating >= 7.8 AND popularity_score >= 2500.0))",
                arrayOf("%|${genre.title}|%"),
                "display_score DESC, release_year DESC"
            )
        }
    }

    private fun findSupabaseItemsForGenre(genre: GenreOption): List<SupabaseCatalogItem> {
        val snap = getOrBuildCatalogSnapshot()

        if (genre.isAnimationCategory) {
            val animMovies = snap.animatedMoviesAndShorts
            val shortCartoons = animMovies.filter { item ->
                !isShortCartoonNoise(item) && item.genres.any { g ->
                    g.equals("Klasični crtići", ignoreCase = true) ||
                        g.equals("Disney kratki crtići", ignoreCase = true)
                }
            }
            val featureAnim = animMovies.filter { item ->
                item.genres.none { g ->
                    g.equals("Klasični crtići", ignoreCase = true) ||
                        g.equals("Disney kratki crtići", ignoreCase = true)
                }
            }
            val animSeries = snap.animatedSeries

            return when (genre.title) {
                "Top 10 animiranih" -> rankTop10Items(featureAnim.filter { item ->
                    !item.title.equals("Pi", ignoreCase = true) &&
                        (isDisneyOrPixarItem(item) || item.genres.any { g ->
                            g.equals("Disney i Pixar klasici", ignoreCase = true) ||
                                g.equals("Animirani filmovi", ignoreCase = true) ||
                                g.equals("Ex-Yu crtići", ignoreCase = true)
                        })
                }, minRating = 7.0, minYear = 1995, minPopularity = 900.0)
                "Disney i Pixar klasici" -> featureAnim.filter { isDisneyOrPixarItem(it) }.sortedWith(
                    compareByDescending<SupabaseCatalogItem> { it.rating }.thenByDescending { it.popularityScore }
                )
                "Disney kratki crtići" -> shortCartoons.filter { item ->
                    item.genres.any { g -> g.equals("Disney kratki crtići", ignoreCase = true) } || isDisneyOrPixarItem(item)
                }.sortedWith(
                    compareByDescending<SupabaseCatalogItem> { it.rating }.thenByDescending { it.popularityScore }
                )
                "Animirani filmovi" -> rankCatalogItemsForDisplay(featureAnim.filter { !isDisneyOrPixarItem(it) })
                "Klasični crtići" -> shortCartoons.sortedWith(
                    compareByDescending<SupabaseCatalogItem> { it.rating }.thenByDescending { it.popularityScore }
                )
                "Ex-Yu crtići" -> featureAnim.filter { isExYuFeatureAnimatedItem(it) }.sortedWith(
                    compareByDescending<SupabaseCatalogItem> { it.rating }.thenByDescending { it.popularityScore }
                )
                "Animirane serije" -> rankCatalogItemsForDisplay(animSeries)
                else -> rankCatalogItemsForDisplay(animMovies)
            }
        }

        val typedItems = when {
            genre.isConcertCategory -> snap.concerts
            genre.isSeriesCategory -> snap.liveActionSeries
            else -> snap.liveActionMovies
        }

        return when {
            genre.title.startsWith("Top 10") -> when {
                genre.isConcertCategory -> rankConcertItems(typedItems)
                genre.isSeriesCategory -> rankTop10Items(typedItems, minRating = 7.2, minYear = 1980, minPopularity = 800.0)
                else -> rankTop10Items(typedItems, minRating = 7.0, minYear = 1995, minPopularity = 1200.0)
            }
            genre.isTimeMachineCategory -> {
                val selectedDecade = _timeMachineDecade.value
                val baseTimeMachine = typedItems.filter { item ->
                    item.genres.any { it.equals("Vremeplov", ignoreCase = true) } ||
                        (item.releaseYear in 1890..1969)
                }
                val filteredByDecade = when (selectedDecade) {
                    "60-e" -> baseTimeMachine.filter { it.genres.any { g -> g.equals("60-e", ignoreCase = true) } || it.releaseYear in 1960..1969 }
                    "50-e" -> baseTimeMachine.filter { it.genres.any { g -> g.equals("50-e", ignoreCase = true) } || it.releaseYear in 1950..1959 }
                    "40-e" -> baseTimeMachine.filter { it.genres.any { g -> g.equals("40-e", ignoreCase = true) } || it.releaseYear in 1940..1949 }
                    "30-e" -> baseTimeMachine.filter { it.genres.any { g -> g.equals("30-e", ignoreCase = true) } || it.releaseYear in 1930..1939 }
                    "SILENT" -> baseTimeMachine.filter { it.genres.any { g -> g.equals("Nijemi film", ignoreCase = true) } || (it.releaseYear in 1890..1929) }
                    else -> baseTimeMachine
                }
                rankCatalogItemsForDisplay(filteredByDecade)
            }
            genre.title == "Klasici i Najgledanije" -> rankCatalogItemsForDisplay(typedItems.filter { isAllowedRegionAndLanguage(it) && (it.releaseYear == 0 || it.releaseYear >= 1970 || isTimelessPre1970Blockbuster(it)) })
            genre.title == "Božićni" -> rankCatalogItemsForDisplay(
                (snap.liveActionMovies + snap.animatedMoviesAndShorts).filter { item ->
                    val isHorror = item.genres.any { it.equals("Horor", ignoreCase = true) }
                    val isShortCartoon = item.genres.any {
                        it.equals("Klasični crtići", ignoreCase = true) ||
                            it.equals("Disney kratki crtići", ignoreCase = true)
                    }
                    if (isHorror || isShortCartoon) {
                        false
                    } else {
                        item.genres.any { it.equals("Božićni", ignoreCase = true) } ||
                            christmasFamilyRegex.containsMatchIn("${item.title} ${item.archiveId}")
                    }
                }
            )
            genre.title == "Ex-Yu klasici" || genre.title == "Ex-Yu serije" -> typedItems.filter { isExYuItem(it) }.sortedWith(
                compareByDescending<SupabaseCatalogItem> { it.popularityScore }
                    .thenByDescending { it.rating }
            )
            genre.isConcertCategory -> rankConcertGenreItems(
                typedItems.filter { item -> item.genres.any { it.equals(genre.title, ignoreCase = true) } }
            )
            genre.isSeriesCategory -> rankCatalogItemsForDisplay(
                typedItems.filter { item -> item.genres.any { it.equals(genre.title, ignoreCase = true) } }
            )
            genre.title == "Povijesni" -> typedItems
                .filter { item -> item.genres.any { it.equals("Povijesni", ignoreCase = true) } }
                .sortedWith(
                    compareByDescending<SupabaseCatalogItem> { it.rating }
                        .thenByDescending { it.popularityScore }
                )
            else -> rankCatalogItemsForDisplay(
                typedItems.filter { item ->
                    val matchesGenre = item.genres.any { it.equals(genre.title, ignoreCase = true) }
                    if (!matchesGenre || !isAllowedRegionAndLanguage(item)) return@filter false
                    val isModernOrTimelessBlockbuster = item.releaseYear == 0 ||
                        item.releaseYear >= 1970 ||
                        isTimelessPre1970Blockbuster(item)
                    isModernOrTimelessBlockbuster
                }
            )
        }
    }

    private fun flattenArchiveField(value: Any?): String {
        return when (value) {
            is String -> value.trim()
            is List<*> -> value.joinToString(" ") { it?.toString()?.trim() ?: "" }.trim()
            else -> value?.toString()?.trim() ?: ""
        }
    }

    private suspend fun fetchFromArchiveFallback(
        query: String,
        rows: Int,
        page: Int,
        excludeAdult: Boolean,
        isAdultCategory: Boolean = false,
        searchQueryHint: String = "",
        enforceFullLength: Boolean = false
    ): List<RatedMovie> {
        return try {
            val docs = api.searchMovies(query = query, rows = rows, page = page).response?.docs ?: emptyList()
            docs.mapNotNull { doc ->
                val id = doc.identifier?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
                val title = when (val t = doc.title) {
                    is String -> t.trim()
                    is List<*> -> t.firstOrNull()?.toString()?.trim() ?: id
                    else -> id
                }
                val desc = flattenArchiveField(doc.description)
                val subjectStr = flattenArchiveField(doc.subject)
                val collectionStr = flattenArchiveField(doc.collection)
                val rawCombined = "$id $title $desc $subjectStr $collectionStr"
                val combined = rawCombined.lowercase()

                if (blockedMaleGayRegex.containsMatchIn(rawCombined)) return@mapNotNull null
                if (blockedSpecificAdultKeywords.any { combined.contains(it) }) return@mapNotNull null
                if (isBlockedRegionalOrArabic(combined)) return@mapNotNull null
                if (excludeAdult && (
                        adultLongKeywords.any { combined.contains(it) } ||
                            adultShortRegexes.any { it.containsMatchIn(combined) }
                        )
                ) return@mapNotNull null
                if (isAdultCategory && title.lowercase().contains("adult swim")) return@mapNotNull null
                if (!isAdultCategory && blockedSearchNoiseKeywords.any { combined.contains(it) }) return@mapNotNull null

                val runtimeSeconds = parseRuntimeSeconds(doc.runtime)
                val itemSizeBytes = parseItemSizeBytes(doc.itemSize)

                if (isAdultCategory) {
                    if (runtimeSeconds in 1 until 2100) return@mapNotNull null
                    // Osigurač kad runtime nije upisan (0 ili -1): zahtijevaj >= 350 MB kako ne bi prošli kratki klipovi od 4 min
                    if (runtimeSeconds <= 0 && itemSizeBytes < 350_000_000L) return@mapNotNull null
                }

                if (enforceFullLength) {
                    val looksLikeSeries = seriesIndicatorRegex.containsMatchIn(combined)
                    val minSeconds = if (looksLikeSeries) 18 * 60 else 50 * 60

                    if (runtimeSeconds >= 0) {
                        if (runtimeSeconds < minSeconds) return@mapNotNull null
                    } else {
                        val minSizeBytes = if (looksLikeSeries) 90_000_000L else 250_000_000L
                        if (itemSizeBytes in 1L until minSizeBytes) return@mapNotNull null
                    }
                }

                // Ocjene prikazujemo isključivo s TMDB-a (ne koristimo Archive.org avg_rating)
                val ratingVal = 0.0
                val ratingStr = if (ratingVal > 0.0) String.format("%.1f", ratingVal) else ""

                val score = if (searchQueryHint.isNotBlank()) {
                    computeSearchRelevance(
                        title = title,
                        identifier = id,
                        description = desc,
                        rawQuery = searchQueryHint,
                        isFromSupabase = false,
                        baseQualityScore = ratingVal * 100.0
                    )
                } else {
                    ratingVal * 100.0
                }

                RatedMovie(
                    movie = ArchiveMovie(identifier = id, title = title),
                    rating = ratingStr,
                    relevanceScore = score
                )
            }
        } catch (e: Exception) {
            emptyList()
        }
    }

    private fun parseRuntimeSeconds(runtimeValue: Any?): Int {
        val raw = when (runtimeValue) {
            is String -> runtimeValue.trim()
            is List<*> -> runtimeValue.firstOrNull()?.toString()?.trim() ?: ""
            is Number -> runtimeValue.toString()
            else -> ""
        }
        if (raw.isEmpty()) return -1
        if (raw.contains(":")) {
            val parts = raw.split(":").mapNotNull { it.trim().toDoubleOrNull()?.toInt() }
            return when (parts.size) {
                3 -> parts[0] * 3600 + parts[1] * 60 + parts[2]
                2 -> parts[0] * 60 + parts[1]
                else -> -1
            }
        }
        val numeric = numericCleanRegex.replace(raw, "").toDoubleOrNull() ?: return -1
        return if (numeric <= 300.0) (numeric * 60.0).toInt() else numeric.toInt()
    }

    private fun parseItemSizeBytes(sizeValue: Any?): Long {
        return when (sizeValue) {
            is Number -> sizeValue.toLong()
            is String -> sizeValue.trim().toLongOrNull() ?: 0L
            is List<*> -> sizeValue.firstOrNull()?.toString()?.trim()?.toLongOrNull() ?: 0L
            else -> 0L
        }
    }

    fun removeSeriesFromUi(archiveId: String) {
        SupabaseRepository.hideEmptySeriesFromMemory(archiveId)
        cachedSnapshot = null
        viewModelScope.launch {
            rebuildCategoriesFromSupabase(fastBootMoviesFirst = false)
        }
    }

    private fun resolveLatinDisplayTitle(rawTitle: String, archiveId: String): String {
        if (!nonLatinTitleRegex.containsMatchIn(rawTitle)) return rawTitle
        val baseSlug = archiveId.substringBefore(",tmdb-").substringBefore(",mp4").trim()
        val cleaned = baseSlug
            .replace(Regex("(?i)^(?:filmography-|popcornarchive-)"), "")
            .replace(Regex("[._-]+"), " ")
            .replace(Regex("\\b(19\\d{2}|20\\d{2}|1080p|720p|480p|bluray|webrip|x264|x265|hevc)\\b", RegexOption.IGNORE_CASE), " ")
            .replace(Regex("\\s+"), " ")
            .trim()
            .replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
        return cleaned.ifBlank { rawTitle }
    }

    private fun SupabaseCatalogItem.toArchiveMovie(): ArchiveMovie {
        val safeTitle = resolveLatinDisplayTitle(title, archiveId)
        return ArchiveMovie(
            identifier = archiveId,
            title = safeTitle,
            year = if (releaseYear > 0) releaseYear.toString() else null,
            description = descriptionHr.takeIf { it.isNotBlank() }
        )
    }
}
