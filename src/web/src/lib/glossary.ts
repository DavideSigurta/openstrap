import type { Locale } from './i18n';

/**
 * Bilingual Metric Literacy Glossary (`en` + `it`) aligned with `docs/DESIGN_SYSTEM.md` §5.
 */

export type MetricGlossaryCategory = 'readiness' | 'load' | 'sleep' | 'baseline';

export type MetricGlossaryId =
  | 'recovery'
  | 'hrv'
  | 'rhr'
  | 'strain'
  | 'trimp'
  | 'hybrid_load'
  | 'srpe'
  | 'sleep_metrics'
  | 'sri'
  | 'social_jetlag'
  | 'hrr'
  | 'time_above_85'
  | 'resp_rate'
  | 'skin_temp'
  | 'calories'
  | 'hybrid_steps'
  | 'baselines_calibrating';

export interface MetricGlossaryEntry {
  id: MetricGlossaryId;
  title: string;
  unit?: string;
  category: MetricGlossaryCategory;
  tooltip: string;
  whatIs: string;
  howToRead: string;
  whenToCare: string;
}

const GLOSSARY_CATEGORY_LABELS_BY_LOCALE: Record<Locale, Record<MetricGlossaryCategory, string>> = {
  en: {
    readiness: 'Readiness & Heart',
    load: 'Load & Training',
    sleep: 'Sleep & Rhythm',
    baseline: 'Baselines & Calibration',
  },
  it: {
    readiness: 'Prontezza & Cuore',
    load: 'Carico & Allenamento',
    sleep: 'Sonno & Ritmo',
    baseline: 'Baseline & Calibrazione',
  },
};

const METRIC_GLOSSARY_EN: readonly MetricGlossaryEntry[] = [
  {
    id: 'recovery',
    title: 'Recovery',
    unit: '0–100%',
    category: 'readiness',
    tooltip:
      'Daily physical readiness estimate based on HRV, RHR, and sleep relative to your personal baseline.',
    whatIs:
      'A composite 0–100 score combining how far your HRV (55%), RHR (20%), and sleep (25%) deviate from your personal rolling norm over recent weeks.',
    howToRead:
      'Green (≥ 67%) indicates strong recovery and readiness for demanding sessions; Yellow (34–66%) reflects normal baseline/maintenance; Red (< 34%) suggests reduced recovery or accumulated stress.',
    whenToCare:
      'A single yellow or red day after a hard workout or short night is normal; 3+ consecutive red days are a helpful cue to dial back load, prioritize sleep, or check for early signs of illness.',
  },
  {
    id: 'hrv',
    title: 'HRV / RMSSD',
    unit: 'ms',
    category: 'readiness',
    tooltip:
      'Millisecond variation between consecutive heartbeats during sleep: reflects parasympathetic (recovery) nervous system tone.',
    whatIs:
      'Nocturnal median RMSSD calculated over clean 5-minute windows of RR intervals (tracked on a logarithmic ln(RMSSD) scale for personal baselines).',
    howToRead:
      'Compare against your personal band, not other people. Values inside or above your band indicate healthy vagal tone; values noticeably below point to elevated autonomic stress.',
    whenToCare:
      'When it stays below your EWMA ± MAD band for multiple consecutive nights (especially alongside rising RHR), or if nocturnal RR coverage drops sharply (loose strap fit).',
  },
  {
    id: 'rhr',
    title: 'RHR — Resting Heart Rate',
    unit: 'bpm',
    category: 'readiness',
    tooltip:
      'Lowest stable heart rate reached during sleep (10th percentile of 5-minute rolling averages).',
    whatIs:
      'An indicator of cardiovascular efficiency and systemic physiological load measured during your main sleep episode.',
    howToRead:
      'Lower values relative to your personal mean generally indicate better recovery and aerobic fitness; an elevated RHR signals your body is working harder even at rest.',
    whenToCare:
      'A jump of +4 bpm or more above your baseline for 2+ nights often accompanies accumulated fatigue, evening alcohol, a late heavy meal, high stress, or an oncoming infection.',
  },
  {
    id: 'strain',
    title: 'Strain',
    unit: '0–21',
    category: 'load',
    tooltip:
      'Daily cardiovascular load on a logarithmic 0–21 scale: the higher you climb, the more effort it takes to add another point.',
    whatIs:
      'A 0–21 logarithmic mapping of cardiovascular work (TRIMP) accumulated from wake-up to the next sleep onset (provisional while the current day is still in progress).',
    howToRead:
      'Around 8–10 is a light active day; 12–15 includes a moderate-to-challenging workout; 16–18+ represents very high cardio load. Because the scale is logarithmic, moving from 15 to 18 takes far more effort than 6 to 9.',
    whenToCare:
      'When high-Strain days stack up with low Recovery across several days, or when a strength workout shows low Strain — that is expected, so look at Hybrid Load and sRPE instead.',
  },
  {
    id: 'trimp',
    title: 'TRIMP (Edwards)',
    unit: 'pt',
    category: 'load',
    tooltip: 'Weighted sum of minutes spent in heart rate zones Z1–Z5 (%HRmax).',
    whatIs:
      'Linear unit of cardiovascular load: each minute in Z1 counts as 1 point, Z2 as 2, Z3 as 3, Z4 as 4, and Z5 as 5.',
    howToRead:
      'Unlike Strain (which is compressed onto 0–21), TRIMP adds up cleanly across sessions and weeks to compare true aerobic volume.',
    whenToCare:
      'When comparing total weekly cardio load or checking whether one Padel or Cycling session was genuinely more intense than another of the same duration.',
  },
  {
    id: 'hybrid_load',
    title: 'Hybrid Load',
    unit: 'AU',
    category: 'load',
    tooltip:
      'Total load integrating cardiovascular work (TRIMP) and perceived neuromuscular effort (sRPE) across workouts.',
    whatIs:
      'For each workout it takes the higher of TRIMP and (sRPE × duration_min) / 3, then adds the remaining daily non-workout TRIMP.',
    howToRead:
      'In strength training (where heart rate stays modest while muscles work hard), it prevents underestimating fatigue; in intense cardio, measured heart rate dominates.',
    whenToCare:
      'When planning a week that mixes Strength with cardio sports (Padel, Cycling, HIIT): it gives a more honest picture of total training stress than Strain alone.',
  },
  {
    id: 'srpe',
    title: 'sRPE — Session Perceived Exertion',
    unit: '1–10',
    category: 'load',
    tooltip:
      'Subjective 1 (very easy) to 10 (maximal) rating of how hard the entire session felt.',
    whatIs:
      'Validated session-RPE scale (Foster): multiplied by workout duration in minutes, it captures internal load even when heart rate alone does not tell the whole story.',
    howToRead:
      '3–4 easy/technical; 5–6 moderate; 7–8 hard/demanding; 9–10 near maximal. Best logged 15–30 minutes after finishing, rating the session as a whole.',
    whenToCare:
      'When sRPE climbs noticeably for the same workout (same weights or pace feeling like an 8 instead of a 6): a strong early indicator of accumulated fatigue.',
  },
  {
    id: 'sleep_metrics',
    title: 'Sleep, Efficiency, WASO & SPT',
    unit: 'h / %',
    category: 'sleep',
    tooltip:
      'Actual sleep duration (TST) within the total sleep period (SPT), minus wake after sleep onset (WASO).',
    whatIs:
      'SPT is the span from sleep onset to final wake; WASO is awake minutes after onset; TST is actual sleep (SPT − WASO); Efficiency is TST / SPT (excluding missing-signal gaps). Deep/REM/Light stages are actigraphy + cardiac estimates without EEG.',
    howToRead:
      'Duration (TST), schedule timing, and WASO are the most reliable metrics. Efficiency around ≥ 85–90% indicates continuous sleep; Deep/REM shares are best read across multi-week trends rather than a single night.',
    whenToCare:
      'When TST stays consistently below your target or WASO rises for several nights. If you see missing-signal blocks, check wrist strap fit before drawing conclusions.',
  },
  {
    id: 'sri',
    title: 'SRI — Sleep Regularity Index',
    unit: '0–100',
    category: 'sleep',
    tooltip:
      'How often you are asleep or awake at the same clock times from one day to the next (100 = identical schedule).',
    whatIs:
      'Validated index (Phillips 2017) comparing each 30-second epoch of a day with the exact same clock time the following day.',
    howToRead:
      'Values ≥ 80 indicate a very regular circadian routine; 65–79 is fair; < 65 reflects highly variable sleep/wake schedules.',
    whenToCare:
      'When you sleep enough hours yet still feel groggy or see erratic Recovery: stabilizing sleep timing often helps more than adding isolated catch-up hours on weekends.',
  },
  {
    id: 'social_jetlag',
    title: 'Social Jetlag',
    unit: 'min',
    category: 'sleep',
    tooltip: 'Shift in median sleep midpoint between weekends (Sat–Sun) and weekdays (Mon–Fri).',
    whatIs:
      'Difference in minutes between the midpoint of weekend sleep and weekday sleep over the past 14 days.',
    howToRead:
      'Under 30–45 min shows strong circadian alignment; 45–90 min is moderate; over 90 min feels like shifting time zones every Monday morning.',
    whenToCare:
      'If Monday/Tuesday feels sluggish or Recovery dips early in the week despite sleeping longer on weekends.',
  },
  {
    id: 'hrr',
    title: "HRR 1' / 2' — Heart Rate Recovery",
    unit: 'bpm',
    category: 'readiness',
    tooltip:
      'Heart rate change 1 and 2 minutes after workout end: − means heart rate dropped, + means heart rate was still rising.',
    whatIs:
      'Difference between the robust peak heart rate in the final 2 minutes of a workout and heart rate at +60 s (HRR 1′) and +120 s (HRR 2′).',
    howToRead:
      'The − sign means heart rate dropped post-effort (e.g. −24 bpm): a larger drop reflects faster vagal reactivation and stronger cardiometabolic fitness. A + sign (e.g. +3 bpm) means heart rate kept rising in the first minute post-session (e.g. continuing to move or stopping on a spike). Always compare trends under the same protocol (active cooldown vs passive rest).',
    whenToCare:
      'Across 30–90 day trends: progressive improvement for the same sport/protocol is a strong sign of adaptation; a persistent decline can signal fatigue. Optical wrist sensors have a slight 3–8 s lag versus a chest strap.',
  },
  {
    id: 'time_above_85',
    title: 'Time ≥ 85% HRmax',
    unit: 'min',
    category: 'load',
    tooltip:
      'Minutes spent at high cardiac intensity (at least 85% of your maximum heart rate).',
    whatIs:
      'Cumulative workout or weekly time where heart rate reaches or exceeds 0.85 × HRmax.',
    howToRead:
      'A potent cardiovascular stimulus (improves peak aerobic capacity) with a high recovery cost: balance it against Recovery and weekly volume.',
    whenToCare:
      'When auditing the balance between easy volume (Z2) and high-intensity work over 7–30 days, or checking if your profile HRmax is set too low or too high.',
  },
  {
    id: 'resp_rate',
    title: 'Respiratory Rate',
    unit: 'breaths/min',
    category: 'readiness',
    tooltip:
      'Breaths per minute estimated during sleep from inter-beat intervals and compared with your personal baseline.',
    whatIs:
      'Nocturnal breaths-per-minute estimate derived from cardiac inter-beat modulation during sleep and compared against your recent rolling norm. Observational metric: it does not currently alter the Recovery score.',
    howToRead:
      'Focus on deviation from your personal band rather than the raw value. Stable readings within band indicate normal nocturnal breathing; sustained deviations can be an early physiological signal alongside HRV, RHR, and skin temperature.',
    whenToCare:
      'If respiratory rate stays outside your band for several nights in a row, especially alongside elevated RHR or low Recovery: it may accompany stress, fatigue, or an oncoming illness.',
  },
  {
    id: 'skin_temp',
    title: 'Skin Temperature',
    unit: 'deviation',
    category: 'readiness',
    tooltip:
      'Nocturnal wrist temperature variation relative to your personal band, without absolute degrees.',
    whatIs:
      'Relative deviation of nocturnal wrist skin temperature from your recent personal baseline. Absolute degrees are intentionally omitted: the wrist sensor tracks relative variation, and the first few nights remain in calibration.',
    howToRead:
      'Read the shift relative to your band: within band is normal, slight shifts are common and transient, while sustained out-of-band readings can indicate physiological stress or incomplete recovery.',
    whenToCare:
      'When a persistent rise or drop outside your band accompanies low Recovery, elevated RHR, or disturbed sleep across multiple nights: a useful early cue to ease load and monitor how you feel.',
  },
  {
    id: 'calories',
    title: 'Calories',
    unit: 'kcal',
    category: 'load',
    tooltip:
      '24-hour energy expenditure estimate: basal metabolic rate, daily activity, and logged workouts, without double counting.',
    whatIs:
      'Estimated daily energy expenditure split into basal metabolic rate, daily non-workout activity, and logged workouts. Components are kept separate to avoid double counting, with typical physiological estimation uncertainty of ±15–25%.',
    howToRead:
      'During the day the value is partial and grows as the day progresses; once the day closes it represents the full 24-hour estimate. Compare across trends and similar days rather than treating it as an exact clinical figure.',
    whenToCare:
      'When tracking habitual energy expenditure or checking how workouts and daily movement affect your total. Missing strap wear time or unlogged workouts will make the estimate incomplete.',
  },
  {
    id: 'hybrid_steps',
    title: 'Hybrid Steps',
    unit: 'steps',
    category: 'load',
    tooltip:
      'Daily steps prioritized from the iPhone motion sensor; only when the phone stays still does the wrist strap add a conservative auxiliary estimate, always shown separately.',
    whatIs:
      'Daily step count anchored primarily on the iPhone motion sensor without ever double counting. When the phone remains stationary while the wrist detects sustained movement with active heart rate, the wrist strap adds a conservative auxiliary estimate. Both sources always stay transparent: iPhone steps and wrist strap auxiliary estimate.',
    howToRead:
      'Check both total steps and source composition: the iPhone share is primary and most accurate, while the wrist strap estimate only fills windows when the phone was stationary. Do not add them twice — the hybrid total already combines them once.',
    whenToCare:
      'When comparing steps across days or weeks, make sure your phone has synced motion data: without iPhone steps, the hybrid total is not shown. If the auxiliary share spikes on a given day, check whether the phone stayed put while your wrist was moving.',
  },
  {
    id: 'baselines_calibrating',
    title: 'EWMA / MAD Baselines & Calibration',
    category: 'baseline',
    tooltip: 'Dynamic personal range over recent weeks, resilient to single outlier spikes.',
    whatIs:
      'Exponentially weighted moving average over valid nights (EWMA, 14-valid-night half-life, always computed through yesterday to avoid self-influence) paired with a robust variability band (MAD, protected against single ±3σ outliers).',
    howToRead:
      'Metrics are meaningful relative to your personal gray band. Below 4 valid nights the system stays in calibration (X/4 nights to baseline); between 4 and 13 nights the baseline is active but initial; from 14 nights onward it is established. Gaps over 10 days mark the baseline as stale.',
    whenToCare:
      'During your first few days of use (hiding Recovery during calibration is an intentional rigor guardrail) or when returning after a long break without wearing the wrist strap.',
  },
];

const METRIC_GLOSSARY_IT: readonly MetricGlossaryEntry[] = [
  {
    id: 'recovery',
    title: 'Recovery',
    unit: '0–100%',
    category: 'readiness',
    tooltip:
      'Stima giornaliera di prontezza fisica basata su HRV, RHR e sonno rispetto alla tua baseline personale.',
    whatIs:
      'Indice composito da 0 a 100 che combina quanto HRV (55%), RHR (20%) e sonno (25%) si discostano dalla tua norma personale delle ultime settimane.',
    howToRead:
      'Verde (≥ 67%) indica buon recupero e disponibilità a sedute impegnative; Giallo (34–66%) indica condizione normale/mantenimento; Rosso (< 34%) suggerisce recupero ridotto o stress accumulato.',
    whenToCare:
      'Un singolo giorno giallo o rosso dopo un allenamento intenso o una notte corta è fisiologico; 3+ giorni rossi consecutivi sono un segnale utile per alleggerire carico, curare il sonno o verificare eventuali sintomi di malessere.',
  },
  {
    id: 'hrv',
    title: 'HRV / RMSSD',
    unit: 'ms',
    category: 'readiness',
    tooltip:
      'Variabilità in millisecondi tra un battito e il successivo nel sonno: riflette l’attività del sistema parasimpatico (recupero).',
    whatIs:
      'Mediana notturna della RMSSD calcolata su finestre pulite di 5 minuti di intervalli RR (usata in scala logaritmica ln(RMSSD) per le baseline).',
    howToRead:
      'Conta il confronto con la tua banda personale, non il confronto con altre persone. Valori sopra o dentro la banda indicano buon tono vagale; valori nettamente sotto indicano maggiore stress autonomico.',
    whenToCare:
      'Quando resta stabilmente sotto la tua banda EWMA ± MAD per più notti di fila (specie se associata a RHR in aumento), o se la copertura RR notturna scende molto (cinturino lento).',
  },
  {
    id: 'rhr',
    title: 'RHR — Frequenza Cardiaca a Riposo',
    unit: 'bpm',
    category: 'readiness',
    tooltip:
      'Frequenza cardiaca più bassa e stabile raggiunta durante il sonno (10° percentile delle medie mobili a 5 minuti).',
    whatIs:
      'Indicatore di efficienza cardiovascolare e carico fisiologico sistemico misurato durante il sonno principale.',
    howToRead:
      'Più bassa rispetto alla tua media personale significa in genere recupero migliore e buona forma aerobica; una RHR più alta segnala che il corpo sta lavorando di più anche a riposo.',
    whenToCare:
      'Un rialzo di +4 o più bpm sopra la tua baseline per 2+ notti spesso accompagna stanchezza accumulata, alcool serale, pasto pesante tardi, stress elevato o un’infezione in arrivo.',
  },
  {
    id: 'strain',
    title: 'Strain',
    unit: '0–21',
    category: 'load',
    tooltip:
      'Carico cardiovascolare giornaliero su scala logaritmica 0–21: più sali, più sforzo serve per guadagnare un altro punto.',
    whatIs:
      'Mappatura su scala 0–21 del lavoro cardiovascolare (TRIMP) accumulato dal risveglio all’addormentamento successivo (durante la giornata in corso è provvisorio).',
    howToRead:
      'Intorno a 8–10 è una giornata attiva leggera; 12–15 include una seduta moderata/impegnativa; 16–18+ rappresenta un carico cardio molto alto. Essendo logaritmica, passare da 15 a 18 richiede molto più sforzo che da 6 a 9.',
    whenToCare:
      'Quando accumuli giornate ad alto Strain con Recovery basso per più giorni di fila, oppure quando un allenamento di pesi mostra Strain basso: è normale, in quel caso guarda Carico ibrido e sRPE.',
  },
  {
    id: 'trimp',
    title: 'TRIMP (Edwards)',
    unit: 'pt',
    category: 'load',
    tooltip: 'Somma pesata dei minuti trascorsi nelle zone di frequenza cardiaca Z1–Z5 (%HRmax).',
    whatIs:
      'Unità lineare di carico cardiovascolare: ogni minuto in Z1 vale 1 punto, Z2 vale 2, Z3 vale 3, Z4 vale 4 e Z5 vale 5.',
    howToRead:
      'A differenza dello Strain (che è compresso 0–21), il TRIMP si può sommare facilmente tra sedute e settimane per confrontare i volumi aerobici reali.',
    whenToCare:
      'Quando vuoi confrontare il carico settimanale totale o verificare se una seduta di Padel o Cyclette è stata davvero più intensa di un’altra a parità di durata.',
  },
  {
    id: 'hybrid_load',
    title: 'Carico ibrido',
    unit: 'AU',
    category: 'load',
    tooltip:
      'Carico totale che integra il lavoro cardiovascolare (TRIMP) e quello neuromuscolare percepito (sRPE) nei workout.',
    whatIs:
      'Per ogni allenamento prende il valore maggiore tra TRIMP e (sRPE × durata_min) / 3, sommandolo poi al TRIMP del resto della giornata.',
    howToRead:
      'Nei pesi (dove il cuore sale poco ma i muscoli lavorano molto) evita di sottostimare la fatica; nel cardio intenso prevale invece il battito cardiaco misurato.',
    whenToCare:
      'Quando programmi la settimana combinando Pesi e sport cardio (Padel, Cyclette, HIIT): ti dà un bilancio più onesto dello stress totale rispetto al solo Strain.',
  },
  {
    id: 'srpe',
    title: 'sRPE — Fatica Percepita di Seduta',
    unit: '1–10',
    category: 'load',
    tooltip:
      'Valutazione soggettiva da 1 (leggerissimo) a 10 (massimale) di quanto è stata dura l’intera seduta.',
    whatIs:
      'Scala validata di sforzo percepito (Foster): moltiplicata per i minuti di allenamento misura il carico interno anche quando la frequenza cardiaca non racconta tutto.',
    howToRead:
      '3–4 seduta facile/tecnica; 5–6 moderata; 7–8 impegnativa/dura; 9–10 vicina al limite. Meglio registrarla 15–30 minuti dopo la fine, valutando la seduta nel suo complesso.',
    whenToCare:
      'Quando la tua sRPE sale molto a parità di allenamento (es. stessi carichi o stesso ritmo, ma lo senti 8 invece di 6): è un ottimo segnale precoce di fatica accumulata.',
  },
  {
    id: 'sleep_metrics',
    title: 'Sonno, Efficienza, WASO & SPT',
    unit: 'h / %',
    category: 'sleep',
    tooltip:
      'Durata effettiva di sonno (TST) dentro la finestra totale a letto addormentato (SPT), al netto dei risvegli (WASO).',
    whatIs:
      'SPT è il tempo tra addormentamento e risveglio finale; WASO sono i minuti di veglia dopo l’addormentamento; TST è il sonno effettivo (SPT − WASO); Efficienza è TST / SPT (escludendo eventuali buchi di segnale). Le fasi Deep/REM/Light sono stime actigrafiche + cardiache senza EEG.',
    howToRead:
      'Durata (TST), orari e WASO sono i numeri più solidi. Un’efficienza intorno a ≥ 85–90% indica sonno continuo; le percentuali di Deep/REM vanno lette sui trend di più settimane più che sulla singola notte.',
    whenToCare:
      'Quando TST scende sistematicamente sotto il tuo target o WASO aumenta per più notti. Se vedi blocchi di segnale assente, controlla aderenza del cinturino prima di trarre conclusioni.',
  },
  {
    id: 'sri',
    title: 'SRI — Sleep Regularity Index',
    unit: '0–100',
    category: 'sleep',
    tooltip:
      'Quanto spesso sei addormentato o sveglio alle stesse ore da un giorno all’altro (100 = orari identici).',
    whatIs:
      'Indice validato (Phillips 2017) che confronta ogni epoca di 30 secondi di una giornata con la stessa identica ora del giorno successivo.',
    howToRead:
      'Valori ≥ 80 indicano routine circadiana molto regolare; 65–79 discreta; < 65 indica orari molto variabili tra una giornata e l’altra.',
    whenToCare:
      'Quando dormi ore sufficienti ma ti senti comunque poco lucido o con Recovery ballerino: spesso migliorare la regolarità degli orari aiuta più che aggiungere minuti isolati nel weekend.',
  },
  {
    id: 'social_jetlag',
    title: 'Social Jetlag',
    unit: 'min',
    category: 'sleep',
    tooltip: 'Differenza di orario mediano del sonno tra weekend (Sab–Dom) e giorni feriali (Lun–Ven).',
    whatIs:
      'Distanza in minuti tra il punto medio del sonno nei risvegli del fine settimana e quello dei giorni lavorativi sugli ultimi 14 giorni.',
    howToRead:
      'Sotto 30–45 min l’allineamento circadiano è ottimo; tra 45 e 90 min è moderato; sopra 90 min equivale a fare un mini fuso orario ogni lunedì mattina.',
    whenToCare:
      'Se il lunedì/martedì fatichi a carburare o vedi cali ricorrenti di Recovery a inizio settimana nonostante molte ore dormite nel weekend.',
  },
  {
    id: 'hrr',
    title: "HRR 1' / 2' — Heart Rate Recovery",
    unit: 'bpm',
    category: 'readiness',
    tooltip:
      'Variazione della frequenza cardiaca 1 e 2 minuti dopo la fine dell’allenamento: − indica un calo dei battiti, + una frequenza ancora in salita.',
    whatIs:
      'Differenza tra il picco robusto di frequenza cardiaca negli ultimi 2 minuti di workout e la frequenza misurata a +60 s (HRR 1′) e +120 s (HRR 2′).',
    howToRead:
      'Il segno − indica un calo dei battiti dopo lo sforzo (es. −24 bpm): più ampio è il calo, più pronta è la riattivazione vagale e migliore la fitness cardiometabolica. Il segno + (es. +3 bpm) indica una frequenza ancora in salita nel primo minuto post-sforzo (ad esempio se continui a muoverti o fermi la sessione su un picco). Confronta i trend solo a parità di protocollo (attivo in movimento vs passivo fermo).',
    whenToCare:
      'Sui trend di 30–90 giorni: un miglioramento progressivo a parità di sport/protocollo è un ottimo segno di adattamento; un calo persistente può segnalare affaticamento. Il sensore ottico da polso ha un lieve ritardo di 3–8 s rispetto a una fascia toracica.',
  },
  {
    id: 'time_above_85',
    title: 'Tempo ≥ 85% HRmax',
    unit: 'min',
    category: 'load',
    tooltip:
      'Minuti trascorsi ad alta intensità cardiaca (almeno l’85% della tua frequenza cardiaca massima).',
    whatIs:
      'Tempo cumulativo del workout o della settimana in cui la frequenza cardiaca raggiunge o supera 0,85 × HRmax.',
    howToRead:
      'È uno stimolo cardiovascolare potente (migliora capacità aerobica di picco), ma ha un costo di recupero elevato: va dosato rispetto allo stato di Recovery e al resto della settimana.',
    whenToCare:
      'Quando verifichi l’equilibrio tra volume facile (Z2) e stimoli intensi su 7–30 giorni, oppure se sospetti che il tuo HRmax nel profilo sia sottostimato o sovrastimato.',
  },
  {
    id: 'resp_rate',
    title: 'Frequenza respiratoria',
    unit: 'atti/min',
    category: 'readiness',
    tooltip:
      'Atti respiratori al minuto stimati durante il sonno dagli intervalli cardiaci e confrontati con la tua baseline personale.',
    whatIs:
      'Stima notturna degli atti respiratori al minuto ricavata dagli intervalli tra i battiti cardiaci durante il sonno e confrontata con la tua norma delle ultime notti. È una metrica osservazionale: per ora non modifica il punteggio di Recovery.',
    howToRead:
      'Conta lo scostamento dalla tua banda personale, non il valore assoluto. Valori stabili dentro la banda indicano una respirazione notturna nella norma; scostamenti duraturi rispetto alla tua baseline possono essere un segnale fisiologico precoce da leggere insieme a HRV, RHR e temperatura cutanea.',
    whenToCare:
      'Se la frequenza respiratoria resta fuori dalla tua banda per più notti di fila, soprattutto insieme a RHR in rialzo o Recovery basso: può accompagnare stress, affaticamento, malessere o un’infezione in arrivo.',
  },
  {
    id: 'skin_temp',
    title: 'Temperatura cutanea',
    unit: 'scostamento',
    category: 'readiness',
    tooltip:
      'Variazione notturna della temperatura al polso rispetto alla tua banda personale, senza gradi assoluti.',
    whatIs:
      'Deviazione relativa della temperatura cutanea notturna al polso rispetto alla tua norma personale delle ultime notti. Non mostriamo gradi assoluti: il sensore misura una variazione rispetto alla tua banda, e nelle prime notti il valore resta in calibrazione.',
    howToRead:
      'Leggi lo scostamento dalla tua banda: dentro la banda la temperatura è nella norma, leggeri scostamenti sono comuni e transitori, mentre valori duraturi fuori banda possono indicare stress fisiologico o recupero incompleto. Le prime notti servono a costruire la tua banda personale.',
    whenToCare:
      'Quando un rialzo o un calo persistente fuori banda accompagna Recovery basso, RHR alta o sonno disturbato per più notti: è un segnale precoce utile per alleggerire il carico e verificare come ti senti.',
  },
  {
    id: 'calories',
    title: 'Calorie',
    unit: 'kcal',
    category: 'load',
    tooltip:
      'Stima del dispendio energetico delle 24 ore: metabolismo basale, attività quotidiana e allenamenti, senza doppi conteggi.',
    whatIs:
      'Stima del dispendio energetico giornaliero scomposta in metabolismo basale, attività quotidiana e allenamenti registrati. Le tre componenti sono tenute separate per evitare doppi conteggi e la stima ha un’incertezza fisiologica tipica di circa ±15–25%.',
    howToRead:
      'Nel corso della giornata il valore è parziale e cresce man mano che il giorno avanza; a giornata conclusa diventa la stima completa delle 24 ore. Confrontalo sui trend e a parità di attività, più che come numero esatto: l’incertezza individuale è ampia.',
    whenToCare:
      'Quando vuoi capire il tuo dispendio abituale o verificare l’impatto di allenamenti e attività quotidiane sul totale. Se mancano dati di portamento del cinturino o di allenamenti, la stima risulta incompleta.',
  },
  {
    id: 'hybrid_steps',
    title: 'Passi ibridi',
    unit: 'passi',
    category: 'load',
    tooltip:
      'Passi giornalieri che arrivano prima dal sensore di movimento dell’iPhone; solo quando il telefono resta fermo il cinturino aggiunge una stima ausiliaria conservativa, sempre mostrata separatamente.',
    whatIs:
      'Conteggio giornaliero dei passi basato in via prioritaria sul sensore di movimento dell’iPhone, senza mai sommare doppi conteggi. Quando il telefono resta fermo e il polso rileva movimento sostenuto con battito cardiaco attivo, il cinturino aggiunge una stima ausiliaria conservativa. Le due sorgenti restano sempre distinte: passi iPhone e stima ausiliaria cinturino.',
    howToRead:
      'Guarda il totale dei passi e la sua composizione: la quota iPhone è quella principale e più affidabile, mentre la stima ausiliaria del cinturino copre solo i momenti in cui il telefono era fermo. Una quota ausiliaria piccola è normale e non va sommata due volte: il totale ibrido la include già una sola volta.',
    whenToCare:
      'Quando confronti i passi tra giorni o settimane, controlla che il telefono abbia sincronizzato i dati: senza passi iPhone il totale ibrido non viene mostrato. Se la stima ausiliaria cresce molto in un giorno, verifica se avevi il telefono fermo ma il polso in movimento.',
  },
  {
    id: 'baselines_calibrating',
    title: 'Baseline EWMA / MAD & Calibrazione',
    category: 'baseline',
    tooltip: 'Fascia personale dinamica delle tue ultime settimane, resistente ai singoli picchi anomali.',
    whatIs:
      'Media esponenziale pesata sulle notti valide (EWMA, emivita 14 notti valide, sempre calcolata fino a ieri per evitare auto-influenza) affiancata da una banda di variabilità robusta (MAD, protetta contro singoli outlier ±3σ).',
    howToRead:
      'Le metriche hanno senso rispetto alla tua fascia grigia. Sotto le 4 notti valide il sistema resta in calibrazione (X/4 notti per baseline); tra 4 e 13 notti la baseline è attiva ma iniziale; da 14 notti in poi è consolidata. Se mancano dati per > 10 giorni, la baseline viene marcata come datata.',
    whenToCare:
      'Durante i primi giorni di utilizzo (l’assenza del Recovery è una scelta di rigore) o al rientro dopo una lunga pausa senza indossare il cinturino.',
  },
];

const METRIC_GLOSSARY_BY_LOCALE: Record<Locale, readonly MetricGlossaryEntry[]> = {
  en: METRIC_GLOSSARY_EN,
  it: METRIC_GLOSSARY_IT,
};

function buildGlossaryMap(
  entries: readonly MetricGlossaryEntry[],
): Record<MetricGlossaryId, MetricGlossaryEntry> {
  return entries.reduce(
    (acc, item) => {
      acc[item.id] = item;
      return acc;
    },
    {} as Record<MetricGlossaryId, MetricGlossaryEntry>,
  );
}

const GLOSSARY_MAP_BY_LOCALE: Record<Locale, Record<MetricGlossaryId, MetricGlossaryEntry>> = {
  en: buildGlossaryMap(METRIC_GLOSSARY_EN),
  it: buildGlossaryMap(METRIC_GLOSSARY_IT),
};

export const GLOSSARY_CATEGORY_LABELS = GLOSSARY_CATEGORY_LABELS_BY_LOCALE.en;
export const METRIC_GLOSSARY = METRIC_GLOSSARY_EN;

export function getGlossaryCategoryLabels(
  locale: Locale = 'en',
): Record<MetricGlossaryCategory, string> {
  return GLOSSARY_CATEGORY_LABELS_BY_LOCALE[locale];
}

export function getMetricGlossary(locale: Locale = 'en'): readonly MetricGlossaryEntry[] {
  return METRIC_GLOSSARY_BY_LOCALE[locale];
}

export function getGlossaryEntry(
  id: MetricGlossaryId,
  locale: Locale = 'en',
): MetricGlossaryEntry {
  return GLOSSARY_MAP_BY_LOCALE[locale][id];
}
