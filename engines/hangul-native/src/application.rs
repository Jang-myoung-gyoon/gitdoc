use crate::{ports::CharacterSizes, size_ranges};

pub(crate) fn apply_sizes<T: CharacterSizes>(
    target: &mut T,
    sizes: Vec<(usize, usize, u32)>,
    count: usize,
) -> Result<(), T::Error>
where
    T::Error: From<&'static str>,
{
    for (first, last, size) in size_ranges::validate(sizes, count)? {
        target.set_size(first, last, size)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::apply_sizes;
    use crate::ports::CharacterSizes;

    #[derive(Default)]
    struct MemoryTarget(Vec<(usize, usize, u32)>);

    impl CharacterSizes for MemoryTarget {
        type Error = &'static str;

        fn set_size(&mut self, first: usize, last: usize, size: u32) -> Result<(), Self::Error> {
            self.0.push((first, last, size));
            Ok(())
        }
    }

    #[test]
    fn validates_the_entire_change_before_touching_the_document() {
        let mut target = MemoryTarget::default();
        assert!(apply_sizes(&mut target, vec![(0, 1, 7), (2, 5, 30)], 4).is_err());
        assert!(target.0.is_empty());
        let valid = vec![(0, 1, 7), (2, 4, 30)];
        apply_sizes(&mut target, valid.clone(), 4).unwrap();
        assert_eq!(target.0, valid);
    }
}
