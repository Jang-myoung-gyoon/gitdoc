pub(crate) trait CharacterSizes {
    type Error;

    fn set_size(&mut self, first: usize, last: usize, size: u32) -> Result<(), Self::Error>;
}
