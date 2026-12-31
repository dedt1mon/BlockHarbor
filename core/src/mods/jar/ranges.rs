//! A conservative subset of loader predicates. Unsupported expressions never
//! become hard conflicts. Version numbers may have more than three components.
use semver::Prerelease;
use std::cmp::Ordering;

struct Number {
    parts: [u64; 12],
    suffix: Option<Prerelease>,
}

impl Number {
    fn parse(raw: &str) -> Option<Self> {
        let core = raw.split_once('+').map_or(raw, |p| p.0);
        let (digits, suffix) = match core.split_once('-') {
            // Fabric's trailing dash denotes the earliest prerelease.
            Some((v, "")) => (v, None),
            Some((v, s)) => (v, Some(Prerelease::new(s).ok()?)),
            None => (core, Some(Prerelease::EMPTY)),
        };
        let mut parts = [0; 12];
        for (i, p) in digits.split('.').enumerate() {
            if !p.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            *parts.get_mut(i)? = p.parse::<u64>().ok()?;
        }
        Some(Self { parts, suffix })
    }

    fn compare(&self, other: &Self) -> Ordering {
        self.parts
            .cmp(&other.parts)
            .then_with(|| self.suffix.cmp(&other.suffix))
    }
}

/// FML uses Maven VersionRange.createFromVersionSpec for TOML entries.
/// A bare release number recommends a version but imposes no restriction
/// (Restriction.EVERYTHING). Only brackets pin a release. Normalize at
/// the TOML boundary, never in matches(): Fabric's bare versions are exact.
pub(super) fn fml_spec(range: String) -> String {
    if range == "(,)"
        || (!range.contains(['?', '$', '[', ']', '(', ')', ',', ' '])
            && Number::parse(&range).is_some())
    {
        "*".into()
    } else {
        range
    }
}

fn maven(version: &Number, mut range: &str) -> Option<bool> {
    let mut matched = false;
    loop {
        let start = range.chars().next()?;
        if !matches!(start, '(' | '[') {
            return None;
        }
        let end = range.find([')', ']'])?;
        let body = range.get(1..end)?.trim();
        let lower = start == '[';
        let upper = range.as_bytes()[end] == b']';
        if let Some((lo, hi)) = body.split_once(',') {
            let (lo, hi) = (lo.trim(), hi.trim());
            if (lo.is_empty() && hi.is_empty())
                || (lo.is_empty() && lower)
                || (hi.is_empty() && upper)
            {
                return None;
            }
            let lo = if lo.is_empty() {
                None
            } else {
                Some(Number::parse(lo)?)
            };
            let hi = if hi.is_empty() {
                None
            } else {
                Some(Number::parse(hi)?)
            };
            if let (Some(a), Some(b)) = (&lo, &hi) {
                let order = a.compare(b);
                if order.is_gt() || (order.is_eq() && !(lower && upper)) {
                    // A malformed interval cannot establish a definite conflict.
                    return None;
                }
            }
            let mut ok = true;
            if let Some(lo) = lo {
                let cmp = version.compare(&lo);
                ok &= cmp.is_gt() || (lower && cmp.is_eq());
            }
            if let Some(hi) = hi {
                let cmp = version.compare(&hi);
                ok &= cmp.is_lt() || (upper && cmp.is_eq());
            }
            matched |= ok;
        } else if lower && upper {
            matched |= version.compare(&Number::parse(body)?).is_eq();
        } else {
            return None;
        }
        range = range.get(end + 1..)?.trim_start();
        if range.is_empty() {
            return Some(matched);
        }
        range = range.strip_prefix(',')?.trim_start();
    }
}

fn atom(actual: &str, part: &str) -> Option<bool> {
    let op = [">=", "<=", "!=", "=", "~", "^", ">", "<"]
        .into_iter()
        .find(|x| part.starts_with(x))
        .unwrap_or("");
    let target = &part[op.len()..];
    if target.is_empty() {
        return None;
    }
    if matches!(op, "" | "=") && target == actual && !target.contains(['?', '$']) {
        return Some(true);
    }
    if matches!(target, "*" | "x" | "X") && matches!(op, "" | "=") {
        return Some(true);
    }
    let num = Number::parse(actual)?;
    if matches!(op, "" | "=" | "!=") && target.split('.').any(|p| matches!(p, "x" | "X" | "*")) {
        let mut wild = false;
        let mut ok = true;
        for (i, p) in target.split('.').enumerate() {
            if matches!(p, "x" | "X" | "*") {
                wild = true;
            } else if wild || !p.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            } else {
                ok &= *num.parts.get(i)? == p.parse::<u64>().ok()?;
            }
        }
        return Some(ok ^ (op == "!="));
    }
    let bound = Number::parse(target)?;
    let cmp = num.compare(&bound);
    Some(match op {
        "" | "=" => cmp.is_eq(),
        "!=" => !cmp.is_eq(),
        ">=" => cmp.is_ge(),
        ">" => cmp.is_gt(),
        "<=" => cmp.is_le(),
        "<" => cmp.is_lt(),
        // Fabric defines ^ by major and ~ by major + minor.
        "^" => cmp.is_ge() && num.parts[0] == bound.parts[0],
        "~" => cmp.is_ge() && num.parts[..2] == bound.parts[..2],
        _ => return None,
    })
}

fn conjunction(actual: &str, range: &str) -> Option<bool> {
    if range.is_empty() {
        return None;
    }
    if range.starts_with(['[', '(']) {
        return maven(&Number::parse(actual)?, range);
    }
    let mut terms = range.split_ascii_whitespace();
    let mut matched = true;
    while let Some(p) = terms.next() {
        let combined;
        let part = if matches!(p, ">=" | "<=" | ">" | "<" | "=" | "~" | "^" | "!=") {
            combined = format!("{p}{}", terms.next()?);
            &combined
        } else {
            p
        };
        matched &= atom(actual, part)?;
    }
    Some(matched)
}

pub(super) fn matches(version: &str, range: &str) -> Option<bool> {
    let (version, range) = (version.trim(), range.trim());
    if range.len() > 1024 || version.len() > 512 {
        return None;
    }
    if range.is_empty() || range == "*" {
        return Some(true);
    }
    if version.is_empty() || version.contains(['?', '$']) {
        return None;
    }
    let mut result = Some(false);
    for clause in range.split("||") {
        match conjunction(version, clause.trim()) {
            Some(true) => return Some(true),
            None => result = None,
            Some(false) => (),
        }
    }
    result
}
