use solana_program::{
    account_info::AccountInfo, clock::Clock, entrypoint::ProgramResult, entrypoint_no_alloc,
    program_error::ProgramError, pubkey::Pubkey, sysvar::Sysvar,
};

entrypoint_no_alloc!(process_instruction);
const LEN: usize = 88;

pub fn process_instruction(
    program_id: &Pubkey,
    accounts: &[AccountInfo],
    digest: &[u8],
) -> ProgramResult {
    let [record, publisher] = accounts else {
        return Err(ProgramError::NotEnoughAccountKeys);
    };
    if record.owner != program_id {
        return Err(ProgramError::IncorrectProgramId);
    }
    if !record.is_signer || !publisher.is_signer {
        return Err(ProgramError::MissingRequiredSignature);
    }
    if !record.is_writable || record.key == publisher.key {
        return Err(ProgramError::InvalidArgument);
    }
    if digest.len() != 32 || digest == [0; 32] {
        return Err(ProgramError::InvalidInstructionData);
    }
    let mut data = record.try_borrow_mut_data()?;
    if data.len() != LEN {
        return Err(ProgramError::InvalidAccountData);
    }
    if data.iter().any(|byte| *byte != 0) {
        return Err(ProgramError::AccountAlreadyInitialized);
    }
    let clock = Clock::get()?;
    data[..8].copy_from_slice(b"TAILCHK1");
    data[8..40].copy_from_slice(digest);
    data[40..72].copy_from_slice(publisher.key.as_ref());
    data[72..80].copy_from_slice(&clock.slot.to_le_bytes());
    data[80..88].copy_from_slice(&clock.unix_timestamp.to_le_bytes());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_unsigned_and_nonempty_records_before_clock() {
        let (program, key, publisher) = (
            Pubkey::new_unique(),
            Pubkey::new_unique(),
            Pubkey::new_unique(),
        );
        let (mut balance, mut payer) = (1, 1);
        let mut data = [0u8; LEN];
        data[87] = 1;
        let mut accounts = [
            AccountInfo::new(&key, false, true, &mut balance, &mut data, &program, false),
            AccountInfo::new(
                &publisher,
                true,
                false,
                &mut payer,
                &mut [],
                &program,
                false,
            ),
        ];
        let call = |a: &[AccountInfo]| process_instruction(&program, a, &[3; 32]);
        assert_eq!(call(&accounts), Err(ProgramError::MissingRequiredSignature));
        accounts[0].is_signer = true;
        assert_eq!(
            call(&accounts),
            Err(ProgramError::AccountAlreadyInitialized)
        );
        assert_eq!(accounts[0].try_borrow_data().unwrap()[87], 1);
    }
}
