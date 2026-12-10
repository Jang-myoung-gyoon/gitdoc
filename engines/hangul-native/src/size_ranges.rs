pub(crate) fn validate(
    sizes: Vec<(usize, usize, u32)>,
    count: usize,
) -> Result<Vec<(usize, usize, u32)>, &'static str> {
    if sizes.is_empty() || sizes.len() > count {
        return Err("invalid size ranges");
    }
    let mut end = 0;
    for &(first, last, size) in &sizes {
        if first < end || first >= last || last > count || !(7..=72).contains(&size) {
            return Err("invalid size range");
        }
        end = last;
    }
    Ok(sizes)
}

#[cfg(test)]
mod tests {
    use super::validate;

    #[test]
    fn validates_ordered_scalar_ranges_before_an_edit() {
        assert_eq!(
            validate(vec![(0, 1, 7), (1, 3, 30)], 3).unwrap(),
            [(0, 1, 7), (1, 3, 30)]
        );
        for ranges in [
            vec![],
            vec![(1, 1, 7)],
            vec![(0, 2, 7), (1, 3, 7)],
            vec![(0, 4, 7)],
            vec![(0, 1, 73)],
        ] {
            assert!(validate(ranges, 3).is_err());
        }
    }
}
