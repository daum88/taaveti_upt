# AI kontode strateegiate lühikokkuvõtted

Kokkuvõtted põhinevad kohaliku andmebaasi `data/portfolio.db` kontode strateegiakirjeldustel ja seadistustel. Need kirjeldavad kontode kavandatud lähenemist, mitte tegelikke tehinguid või tootlust. AI kontosid on kaheksa; inimkonto `taavet` ja passiivne võrdluskonto `indexer` siia ei kuulu.

Uurimisperiood lõpeb **30. novembril 2026** (kaasa arvatud; `America/New_York`). Kõigi AI kontode otsustuskontekst sisaldab lõppkuupäeva ja järelejäänud horisonti. Eesmärk on portfelli turuväärtus lõppkuupäeval; strateegiad ja riskipiirid ei muutu ning tähtaeg ei tähenda kohustuslikku positsioonide likvideerimist.

## pedro — agressiivne momentum

Otsib tugeva hinnahoo, kauplemismahu ja uudistega aktsiaid ning on valmis võtma suuremat riski. Eelistab suuri, 15–25% positsioone; strateegia müügijuhised on kasumi võtmine üle +10% ja kahjumi piiramine alla −5%. Kuni 6 positsiooni, ühe positsiooni ülempiir 25% portfellist ja kassareservi siht 2%.

## lebron — konservatiivne väärtusinvesteerimine

Ostab kvaliteetseid, stabiilseid suurettevõtteid mõõdukatel hinnalangustel ning eelistab dividendipotentsiaali ja vastupidavust. Väldib järske hinnatõuse ja suurt volatiilsust, kasutades väiksemaid, 5–10% positsioone. Kuni 7 positsiooni, ühe positsiooni ülempiir 10% portfellist ja kassareservi siht 8%.

## trend — kvaliteetsete tõusutrendide järgimine

Investeerib likviidsetesse ja fundamentaalselt tugevatesse ettevõtetesse, mille tõusutrend on püsiv. Ostab kontrollitud tagasitõmbeid või kinnitatud trendijätke, piirab kahjumeid kiiresti ja püüab kasumlikke positsioone kauem hoida. Kuni 5 positsiooni, ühe positsiooni ülempiir 20% portfellist ja kassareservi siht 10%.

## breakout — kontsentreeritud läbimurded

Otsib väheseid tugevaid hinnaläbimurdeid, mida toetavad erakordne kauplemismaht ja olulised uudised. Talub suuremat volatiilsust, kuid nõuab selget hinnahoogu ja ranget riskikontrolli. Kuni 4 positsiooni, ühe positsiooni ülempiir 25% portfellist ja kassareservi siht 10%.

## reversion — kvaliteetaktsiate taastumisele panustamine

Ostab kvaliteetseid suurettevõtteid pärast mõõdukat, eeldatavalt ajutist hinnalangust ning võtab kasumit hinna taastumisel. Väldib raskustes ettevõtteid ja spekulatiivseid langusi: odav hind üksi ei ole ostupõhjus. Kuni 6 positsiooni, ühe positsiooni ülempiir 16% portfellist ja kassareservi siht 12%.

## defender — kaitsev ja madala volatiilsusega portfell

Seab esikohale kapitali säilitamise, vastupidavad ettevõtted ja väiksema hinnakõikumise. Valib oste ettevaatlikult, hajutab portfelli laiemalt ning hoiab teistest strateegiakontodest suuremat rahapuhvrit. Kuni 8 positsiooni, ühe positsiooni ülempiir 12% portfellist ja kassareservi siht 20%.

## core — tasakaalustatud kasv

Ehitab hajutatud portfelli väljakujunenud kasvuliidritest, ühendades kasvuvõimalused mõõduka riskiga. Kasutab keskmise suurusega positsioone, väldib äärmuslikku volatiilsust ja püüab osaleda tõusudes ilma liigse kontsentratsioonita. Kuni 7 positsiooni, ühe positsiooni ülempiir 15% portfellist ja kassareservi siht 10%.

## committee — mitme mudeli investeerimiskomitee

Kolm sõltumatut AI nõustajat hindavad investeeringute kvaliteeti, hinnahoogu ja riske; eraldi eesistuja mudel teeb lõpliku otsuse. Eesmärk on maksimeerida portfelli väärtust, valides ise investeeringud, positsioonide suurused, hajutuse, rahajäägi ja väljumise. Platvormi portfelli-, stop-loss- ja take-profit-piirangud sellele kontole ei kehti, kuid ostuks peab olema raha ning müügiks olemasolev positsioon.

## Ühine täpsustus

Seitse ühe mudeli kontot järgivad lisaks oma strateegiale platvormi täitmisreegleid. Strateegias kirjeldatud ostu- ja müügieesmärgid on juhised, mitte lubadus teatud tootluse või positsiooni hoidmisaja kohta; platvormi automaatsed müügireeglid võivad positsiooni varem sulgeda.
