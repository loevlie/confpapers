//! Native speed-ups for confpapers: an exact port of citations._Pool.near (near-identical title matching),
//! run on all cores with rayon. Titles are normalised here when they are plain ASCII without '&';
//! Python passes its own normalisation for the rest, so results never depend on Unicode tables differing.

use pyo3::prelude::*;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

const STOP: [&str; 19] = [
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "in", "is", "of", "on", "or", "the", "to", "towards",
    "via", "with",
];

/// Replace each `\command` (backslash + ASCII letters) with `repl`, like re.sub(r"\\[A-Za-z]+", repl, s).
fn strip_tex(s: &str, repl: &str) -> String {
    let b = s.as_bytes();
    let mut out = String::with_capacity(s.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'\\' && i + 1 < b.len() && b[i + 1].is_ascii_alphabetic() {
            i += 1;
            while i < b.len() && b[i].is_ascii_alphabetic() {
                i += 1;
            }
            out.push_str(repl);
        } else {
            out.push(b[i] as char);
            i += 1;
        }
    }
    out
}

/// Whether a title is normalised here rather than in Python: plain ASCII without '&'.
fn simple(title: &str) -> bool {
    title.is_ascii() && !title.contains('&')
}

/// citations._loose for ASCII titles without '&': norm_title(strip TeX).
fn loose_ascii(title: &str) -> String {
    let t = strip_tex(title, "").to_ascii_lowercase();
    let key: String = t.chars().filter(|c| c.is_ascii_lowercase() || c.is_ascii_digit()).collect();
    if !key.is_empty() {
        return key;
    }
    t.split_ascii_whitespace().collect::<Vec<_>>().join(" ") // squash()
}

/// citations._words for ASCII titles without '&'.
fn words_ascii(title: &str) -> HashSet<String> {
    let t = strip_tex(title, " ").to_ascii_lowercase();
    t.split(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit()))
        .filter(|w| !w.is_empty() && !STOP.contains(w))
        .map(|w| w[..w.len().min(6)].to_string())
        .collect()
}

/// difflib.SequenceMatcher.find_longest_match with no junk (autojunk=False): the longest block, earliest in a,
/// then earliest in b.
fn longest(a: &[char], b: &[char], alo: usize, ahi: usize, blo: usize, bhi: usize, prev: &mut Vec<usize>,
           cur: &mut Vec<usize>) -> (usize, usize, usize) {
    let width = bhi - blo;
    prev.clear();
    prev.resize(width + 1, 0);
    cur.clear();
    cur.resize(width + 1, 0);
    let (mut besti, mut bestj, mut bestk) = (alo, blo, 0);
    for i in alo..ahi {
        for jj in 0..width {
            let k = if a[i] == b[blo + jj] { prev[jj] + 1 } else { 0 };
            cur[jj + 1] = k;
            if k > bestk {
                besti = i + 1 - k;
                bestj = blo + jj + 1 - k;
                bestk = k;
            }
        }
        std::mem::swap(prev, cur);
    }
    (besti, bestj, bestk)
}

/// difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
fn ratio_chars(a: &[char], b: &[char], prev: &mut Vec<usize>, cur: &mut Vec<usize>) -> f64 {
    let total = a.len() + b.len();
    if total == 0 {
        return 1.0;
    }
    let mut matched = 0;
    let mut queue = vec![(0, a.len(), 0, b.len())];
    while let Some((alo, ahi, blo, bhi)) = queue.pop() {
        let (i, j, k) = longest(a, b, alo, ahi, blo, bhi, prev, cur);
        if k > 0 {
            matched += k;
            if alo < i && blo < j {
                queue.push((alo, i, blo, j));
            }
            if i + k < ahi && j + k < bhi {
                queue.push((i + k, ahi, j + k, bhi));
            }
        }
    }
    2.0 * matched as f64 / total as f64
}

/// difflib's quick_ratio: an upper bound on ratio from character counts.
fn quick_ratio(a: &[char], b: &[char]) -> f64 {
    let total = a.len() + b.len();
    if total == 0 {
        return 1.0;
    }
    let mut counts: HashMap<char, i32> = HashMap::new();
    for &c in b {
        *counts.entry(c).or_insert(0) += 1;
    }
    let mut matched = 0;
    for &c in a {
        if let Some(n) = counts.get_mut(&c) {
            if *n > 0 {
                *n -= 1;
                matched += 1;
            }
        }
    }
    2.0 * matched as f64 / total as f64
}

/// ratio(a, b): difflib.SequenceMatcher(None, a, b, autojunk=False).ratio().
#[pyfunction]
fn ratio(a: &str, b: &str) -> f64 {
    let (a, b): (Vec<char>, Vec<char>) = (a.chars().collect(), b.chars().collect());
    ratio_chars(&a, &b, &mut Vec::new(), &mut Vec::new())
}

/// loose(title): citations._loose of a simple title, or None for Python to compute.
#[pyfunction]
fn loose(title: &str) -> Option<String> {
    simple(title).then(|| loose_ascii(title))
}

/// words(title): citations._words of a simple title, sorted, or None for Python to compute.
#[pyfunction]
fn words(title: &str) -> Option<Vec<String>> {
    simple(title).then(|| {
        let mut v: Vec<String> = words_ascii(title).into_iter().collect();
        v.sort();
        v
    })
}

/// One title: its word ids (sorted) and, computed on first use, its loose key.
struct Title<'a> {
    title: &'a str,
    pre_loose: &'a Option<String>,
    words: Vec<u32>,
    n_words: usize,
    loose: OnceLock<Vec<char>>,
}

impl Title<'_> {
    fn loose(&self) -> &[char] {
        self.loose.get_or_init(|| match self.pre_loose {
            Some(k) => k.chars().collect(),
            None => loose_ascii(self.title).chars().collect(),
        })
    }
}

/// Word ids for one title's words, sorted and unique; new words get the next id.
fn intern<'a>(list: &'a [String], vocab: &mut FxHashMap<&'a str, u32>, names: &mut Vec<&'a str>) -> Vec<u32> {
    let mut v: Vec<u32> = list
        .iter()
        .map(|w| {
            let next = names.len() as u32;
            *vocab.entry(w.as_str()).or_insert_with(|| {
                names.push(w.as_str());
                next
            })
        })
        .collect();
    v.sort_unstable();
    v.dedup();
    v
}

/// Each title's words: the ones Python passed, else computed here.
fn word_lists(titles: &[String], pre_words: &[Option<Vec<String>>]) -> Vec<Vec<String>> {
    titles
        .par_iter()
        .zip(pre_words.par_iter())
        .map(|(t, pre)| match pre {
            Some(w) => w.clone(),
            None => words_ascii(t).into_iter().collect(),
        })
        .collect()
}

#[allow(clippy::too_many_arguments)]
/// Work index -> row index of the stored title >= 88% similar, from a year before to two years after the work.
/// Same rules as citations._Pool.near; ties are broken by word, then by row order, so results are stable.
fn near_impl(work_years: &[Option<i64>], work_titles: &[String], work_loose: &[Option<String>],
             work_words: &[Option<Vec<String>>], row_years: &[i64], row_titles: &[String],
             row_loose: &[Option<String>], row_words: &[Option<Vec<String>>]) -> Vec<Option<usize>> {
    let ys: Vec<i64> = work_years.iter().flatten().copied().collect();
    if ys.is_empty() {
        return vec![None; work_titles.len()];
    }
    let (lo, hi) = (ys.iter().min().unwrap() - 1, ys.iter().max().unwrap() + 2);
    // Word ids: the stored titles' words first, so ids of words no stored title has are >= n_vocab.
    let row_lists = word_lists(row_titles, row_words);
    let work_lists = word_lists(work_titles, work_words);
    let mut vocab: FxHashMap<&str, u32> = FxHashMap::default();
    let mut names: Vec<&str> = Vec::new();
    let rows: Vec<Title> = row_lists
        .iter()
        .enumerate()
        .map(|(i, l)| {
            let words = intern(l, &mut vocab, &mut names);
            let n_words = words.len();
            Title { title: &row_titles[i], pre_loose: &row_loose[i], n_words, words, loose: OnceLock::new() }
        })
        .collect();
    let n_vocab = names.len();
    let works: Vec<Title> = work_lists
        .iter()
        .enumerate()
        .map(|(i, l)| {
            let words = intern(l, &mut vocab, &mut names);
            let n_words = words.len();
            Title { title: &work_titles[i], pre_loose: &work_loose[i], n_words, words, loose: OnceLock::new() }
        })
        .collect();
    // df counts stored titles in the year range; index maps (word, year) -> rows, for words in <= 2000 titles.
    let in_range: Vec<usize> = (0..rows.len()).filter(|&r| lo <= row_years[r] && row_years[r] <= hi).collect();
    let mut df = vec![0u32; n_vocab];
    for &r in &in_range {
        for &w in &rows[r].words {
            df[w as usize] += 1;
        }
    }
    let mut index: FxHashMap<(u32, i64), Vec<u32>> = FxHashMap::default();
    for &r in &in_range {
        for &w in &rows[r].words {
            if df[w as usize] <= 2000 {
                index.entry((w, row_years[r])).or_default().push(r as u32);
            }
        }
    }
    works
        .par_iter()
        .enumerate()
        .map_init(|| (Vec::new(), Vec::new()), |(prev, cur), (wi, w)| {
            let wy = work_years[wi]?;
            if w.title.is_empty() {
                return None;
            }
            let mut rare: Vec<u32> =
                w.words.iter().copied().filter(|&x| (x as usize) < n_vocab && df[x as usize] > 0).collect();
            rare.sort_by(|&a, &b| df[a as usize].cmp(&df[b as usize]).then(names[a as usize].cmp(names[b as usize])));
            rare.truncate(3);
            if rare.len() < 2 || df[rare[0] as usize] > 500 {
                return None;
            }
            let sets: Vec<FxHashSet<u32>> = rare
                .iter()
                .map(|&x| (wy - 1..=wy + 2).filter_map(|y| index.get(&(x, y))).flatten().copied().collect())
                .collect();
            let mut cands: Vec<u32> = Vec::new();
            for i in 0..sets.len() {
                for j in i + 1..sets.len() {
                    cands.extend(sets[i].intersection(&sets[j]));
                }
            }
            cands.sort_unstable();
            cands.dedup();
            let k = w.loose();
            if k.is_empty() {
                return None;
            }
            let mut best: Option<usize> = None;
            let mut best_ratio = 0.88; // 0.85-0.88 let in follow-ups by the same authors
            for r in cands {
                let row = &rows[r as usize];
                let shared = sorted_overlap(&w.words, &row.words);
                if (shared as f64) < 0.6 * w.n_words.min(row.n_words) as f64 {
                    continue;
                }
                let k2 = row.loose();
                let (lk, lk2) = (k.len() as f64, k2.len() as f64);
                if !(0.78 * lk <= lk2 && lk2 <= lk / 0.78) {
                    continue;
                }
                if quick_ratio(k2, k) >= best_ratio {
                    let rr = ratio_chars(k2, k, prev, cur);
                    if rr >= best_ratio {
                        best = Some(r as usize);
                        best_ratio = rr;
                    }
                }
            }
            best
        })
        .collect()
}

/// The number of ids two sorted, deduplicated lists share.
fn sorted_overlap(a: &[u32], b: &[u32]) -> usize {
    let (mut i, mut j, mut n) = (0, 0, 0);
    while i < a.len() && j < b.len() {
        match a[i].cmp(&b[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                n += 1;
                i += 1;
                j += 1;
            }
        }
    }
    n
}

/// One title as Python passes it: (id, year, title, loose key or None, words or None). The key and words are
/// None when the title is plain ASCII without '&', in which case they are computed here.
type In = (String, Option<i64>, String, Option<String>, Option<Vec<String>>);

/// near(works, rows, threads=0) -> [(work id, row id)] for each work with a near-identical stored title, using the
/// rules of confpapers.citations._Pool.near. threads=0 uses every core. The GIL is released while it runs.
#[pyfunction]
#[pyo3(signature = (works, rows, threads=0))]
fn near(py: Python<'_>, works: Vec<In>, rows: Vec<In>, threads: usize) -> PyResult<Vec<(String, String)>> {
    let row_years: Vec<i64> = rows.iter().map(|r| r.1.unwrap_or(i64::MIN)).collect();
    let run = || {
        let col = |v: &[In]| -> (Vec<Option<i64>>, Vec<String>, Vec<Option<String>>, Vec<Option<Vec<String>>>) {
            (v.iter().map(|x| x.1).collect(), v.iter().map(|x| x.2.clone()).collect(),
             v.iter().map(|x| x.3.clone()).collect(), v.iter().map(|x| x.4.clone()).collect())
        };
        let (wy, wt, wl, ww) = col(&works);
        let (_, rt, rl, rw) = col(&rows);
        near_impl(&wy, &wt, &wl, &ww, &row_years, &rt, &rl, &rw)
    };
    let found = py.detach(|| {
        if threads == 0 {
            run()
        } else {
            rayon::ThreadPoolBuilder::new().num_threads(threads).build().map(|pool| pool.install(run))
                .unwrap_or_else(|_| run())
        }
    });
    Ok(found
        .into_iter()
        .enumerate()
        .filter_map(|(wi, r)| r.map(|r| (works[wi].0.clone(), rows[r].0.clone())))
        .collect())
}

#[pymodule]
fn confpapers_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(ratio, m)?)?;
    m.add_function(wrap_pyfunction!(loose, m)?)?;
    m.add_function(wrap_pyfunction!(words, m)?)?;
    m.add_function(wrap_pyfunction!(near, m)?)?;
    Ok(())
}
