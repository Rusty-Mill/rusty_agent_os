pub fn calculate(role: u32, n: u32) -> u32 {
    if role == 1 {
        (1..=n).sum()
    } else {
        (2..=n).filter(|&v| (2..v).all(|d| v % d != 0)).count() as u32
    }
}
