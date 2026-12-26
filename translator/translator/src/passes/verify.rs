//! Structural checks over borrowed definitions, including pending globals.
use super::{HashMap, Instruction, Module, Op, Operand, Word};

fn id(inst: &Instruction, index: usize) -> Result<Word, String> {
    match inst.operands.get(index) {
        Some(Operand::IdRef(value)) => Ok(*value),
        _ => Err(format!("expected IdRef at operand {index}")),
    }
}

fn literal(inst: &Instruction, index: usize) -> Result<usize, String> {
    match inst.operands.get(index) {
        Some(Operand::LiteralBit32(n)) => Ok(*n as usize),
        Some(Operand::LiteralBit64(n)) => Ok(*n as usize),
        _ => Err(format!("expected integer at operand {index}")),
    }
}

struct Definitions<'a>(HashMap<Word, &'a Instruction>);

impl Definitions<'_> {
    fn get(&self, key: Word) -> Result<&Instruction, String> {
        self.0
            .get(&key)
            .copied()
            .ok_or_else(|| format!("undefined %{key}"))
    }

    fn ty(&self, value: Word) -> Result<Word, String> {
        self.get(value)?
            .result_type
            .ok_or_else(|| format!("%{value} has no type"))
    }

    fn pointer_parts(&self, ty: Word) -> Result<(Option<&Operand>, Word), String> {
        let ptr = self.get(ty)?;
        if ptr.class.opcode != Op::TypePointer {
            return Err(format!("expected OpTypePointer, got %{ty}"));
        }
        let target = id(ptr, 1)?;
        self.require_type(target)?;
        Ok((ptr.operands.first(), target))
    }

    fn pointee(&self, ty: Word) -> Result<Word, String> {
        Ok(self.pointer_parts(ty)?.1)
    }

    fn require_int_type(&self, key: Word) -> Result<(), String> {
        let ty = self.ty(key)?;
        if self.get(ty)?.class.opcode != Op::TypeInt {
            return Err(format!("expected integer index, got %{key} of type %{ty}"));
        }
        Ok(())
    }

    fn constant(&self, key: Word) -> Result<usize, String> {
        let inst = self.get(key)?;
        self.require_int_type(key)?;
        match inst.class.opcode {
            Op::Constant | Op::SpecConstant => literal(inst, 0),
            Op::ConstantNull => Ok(0),
            _ => Err(format!("expected constant index or length, got %{key}")),
        }
    }

    fn memory(&self, inst: &Instruction) -> Result<(), String> {
        let base = id(inst, 0)?;
        let (base_sc, mut expected) = self.pointer_parts(self.ty(base)?)?;
        let actual = match inst.class.opcode {
            Op::Store => self.ty(id(inst, 1)?)?,
            Op::Load => inst.result_type.ok_or("missing load type")?,
            _ => {
                for index in 1..inst.operands.len() {
                    let aggregate = self.get(expected)?;
                    let key = id(inst, index)?;
                    self.require_int_type(key)?;
                    expected = match aggregate.class.opcode {
                        Op::TypeStruct => {
                            let member = self.constant(key)?;
                            id(aggregate, member)
                                .map_err(|_| format!("struct %{expected} has no member {member}"))?
                        }
                        Op::TypeArray | Op::TypeRuntimeArray | Op::TypeMatrix | Op::TypeVector => {
                            id(aggregate, 0)?
                        }
                        _ => return Err(format!("cannot index %{expected} with %{key}")),
                    };
                }
                let (res_sc, res_pointee) =
                    self.pointer_parts(inst.result_type.ok_or("missing chain type")?)?;
                if res_sc != base_sc {
                    return Err(format!(
                        "base %{base} storage class {base_sc:?} != result {res_sc:?}"
                    ));
                }
                res_pointee
            }
        };
        if expected != actual {
            return Err(format!("base %{base} expects %{expected}, got %{actual}"));
        }
        Ok(())
    }

    fn composite(&self, inst: &Instruction) -> Result<(), String> {
        let ty = self.get(inst.result_type.ok_or("missing composite type")?)?;
        let count = match ty.class.opcode {
            Op::TypeStruct => ty.operands.len(),
            Op::TypeArray => self.constant(id(ty, 1)?)?,
            Op::TypeMatrix | Op::TypeVector => literal(ty, 1)?,
            _ => return Err("expected composite type".into()),
        };
        if count != inst.operands.len() {
            return Err(format!(
                "expected {count} constituents, got {}",
                inst.operands.len()
            ));
        }
        for i in 0..count {
            let member = if ty.class.opcode == Op::TypeStruct {
                i
            } else {
                0
            };
            let expected = id(ty, member)?;
            let actual = self.ty(id(inst, i)?)?;
            if actual != expected {
                return Err(format!("member {i} expects %{expected}, got %{actual}"));
            }
        }
        Ok(())
    }

    fn require_type(&self, key: Word) -> Result<(), String> {
        if !self.get(key)?.class.opcode.is_type() {
            return Err(format!("%{key} is not a type"));
        }
        Ok(())
    }

    fn global(&self, inst: &Instruction) -> Result<(), String> {
        if let Some(ty) = inst.result_type {
            self.require_type(ty)?;
        }
        for (index, operand) in inst.operands.iter().enumerate() {
            if let Operand::IdRef(key) = operand {
                match inst.class.opcode {
                    Op::TypeStruct | Op::TypePointer | Op::TypeRuntimeArray => {
                        self.require_type(*key)?
                    }
                    Op::TypeArray if index == 0 => self.require_type(*key)?,
                    _ => {
                        self.get(*key)?;
                    }
                }
            }
        }
        if inst.class.opcode == Op::ConstantComposite {
            self.composite(inst)?;
        }
        Ok(())
    }
}

fn scan(module: &Module, pending: &[Instruction], mut report: impl FnMut(String)) {
    let mut defs = Definitions(HashMap::default());
    defs.0
        .reserve(module.types_global_values.len() + pending.len());
    let mut check = |inst: &Instruction, result: Result<(), String>| {
        if let Err(reason) = result {
            let label = match inst.result_id {
                Some(key) => format!("%{key}"),
                None => format!("{:?}", inst.operands),
            };
            report(format!("Op{:?} {label}: {reason}", inst.class.opcode));
        }
    };
    for inst in module.types_global_values.iter().chain(pending) {
        check(
            inst,
            defs.global(inst)
                .map_err(|e| format!("{e} (check declaration order)")),
        );
        if let Some(key) = inst.result_id {
            defs.0.insert(key, inst);
        }
    }
    for function in &module.functions {
        for inst in function.all_inst_iter() {
            if let Some(key) = inst.result_id {
                defs.0.insert(key, inst);
            }
        }
        for inst in function.all_inst_iter() {
            if matches!(
                inst.class.opcode,
                Op::Load | Op::Store | Op::AccessChain | Op::InBoundsAccessChain
            ) {
                check(inst, defs.memory(inst));
            }
        }
    }
}

pub(crate) fn verify_module_contracts(module: &Module, pass_name: &str) -> Result<(), String> {
    let mut result = Ok(());
    scan(module, &[], |error| {
        if result.is_ok() {
            result = Err(format!("pass '{pass_name}' broke contract: {error}"));
        }
    });
    result
}

// AIR initially contains byte views and placeholder pointers that later passes
// legalize. Keep the origin of each continuous violation until legalization.
#[derive(Default)]
pub(super) struct Tracker {
    origins: HashMap<String, &'static str>,
    pub(super) first: Option<&'static str>,
}

impl Tracker {
    pub(super) fn observe(&mut self, ctx: &super::Ctx, pass: &'static str) {
        let mut current = HashMap::default();
        self.first = None;
        scan(&ctx.module, &ctx.new_globals, |error| {
            let origin = self.origins.get(&error).copied().unwrap_or(pass);
            self.first.get_or_insert(origin);
            current.insert(error, origin);
        });
        self.origins = current;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::spirv_module::{Block, Function};
    use Operand::{IdRef as Ref, LiteralBit32 as Lit};

    fn fixture() -> Module {
        let mut module = Module::new();
        let pointer = Operand::StorageClass(spirv::StorageClass::Private);
        module.types_global_values = vec![
            Instruction::new(Op::TypeInt, None, Some(1), vec![Lit(32), Lit(0)]),
            Instruction::new(Op::TypeFloat, None, Some(2), vec![Lit(32)]),
            Instruction::new(Op::Constant, Some(1), Some(3), vec![Lit(2)]),
            Instruction::new(Op::Constant, Some(2), Some(4), vec![Lit(0)]),
            Instruction::new(Op::TypeArray, None, Some(5), vec![Ref(1), Ref(3)]),
            Instruction::new(
                Op::ConstantComposite,
                Some(5),
                Some(6),
                vec![Ref(3), Ref(3)],
            ),
            Instruction::new(
                Op::TypePointer,
                None,
                Some(7),
                vec![pointer.clone(), Ref(5)],
            ),
            Instruction::new(Op::Variable, Some(7), Some(8), vec![pointer.clone()]),
            Instruction::new(Op::TypePointer, None, Some(9), vec![pointer, Ref(1)]),
            Instruction::new(Op::Constant, Some(1), Some(10), vec![Lit(0)]),
        ];
        let mut block = Block::new();
        block.instructions = vec![
            Instruction::new(Op::AccessChain, Some(9), Some(11), vec![Ref(8), Ref(10)]),
            Instruction::new(Op::Load, Some(1), Some(12), vec![Ref(11)]),
            Instruction::new(Op::Store, None, None, vec![Ref(11), Ref(12)]),
        ];
        let mut function = Function::new();
        function.blocks.push(block);
        module.functions.push(function);
        verify_module_contracts(&module, "fixture").unwrap();
        module
    }

    fn rejects(module: &Module, op: &str) {
        let error = verify_module_contracts(module, "workgroup").unwrap_err();
        assert!(
            error.starts_with(&format!("pass 'workgroup' broke contract: Op{op} ")),
            "{error}"
        );
    }

    #[test]
    fn store_value() {
        let mut module = fixture();
        module.functions[0].blocks[0].instructions[2].operands[1] = Ref(4);
        rejects(&module, "Store");
    }

    #[test]
    fn load_result() {
        let mut module = fixture();
        module.functions[0].blocks[0].instructions[1].result_type = Some(2);
        rejects(&module, "Load");
    }

    #[test]
    fn chain_result_and_non_pointer_base() {
        let mut module = fixture();
        module.functions[0].blocks[0].instructions[0].result_type = Some(7);
        rejects(&module, "AccessChain");
        module.functions[0].blocks[0].instructions[0] = Instruction::new(
            Op::InBoundsAccessChain,
            Some(9),
            Some(11),
            vec![Ref(3), Ref(10)],
        );
        rejects(&module, "InBoundsAccessChain");
    }

    #[test]
    fn composite_members_and_count() {
        let mut module = fixture();
        module.types_global_values[5].operands[1] = Ref(4);
        rejects(&module, "ConstantComposite");
        module.types_global_values[5].operands.pop();
        rejects(&module, "ConstantComposite");
    }

    #[test]
    fn declaration_order_and_deleted_ids() {
        let mut module = fixture();
        module.types_global_values.swap(4, 5);
        rejects(&module, "ConstantComposite");
        module.types_global_values.swap(4, 5);
        module.types_global_values[4].operands[0] = Ref(99);
        rejects(&module, "TypeArray");
        module.types_global_values.insert(
            0,
            Instruction::new(Op::TypeStruct, None, Some(13), vec![Ref(1)]),
        );
        rejects(&module, "TypeStruct");
    }

    #[test]
    fn records_first_break_and_forgets_repaired_placeholders() {
        let mut ctx = super::super::Ctx::new(fixture());
        let mut tracker = Tracker::default();
        ctx.module.functions[0].blocks[0].instructions[2].operands[1] = Ref(4);
        tracker.observe(&ctx, "workgroup");
        tracker.observe(&ctx, "finalize");
        assert_eq!(tracker.first, Some("workgroup"));
        ctx.module.functions[0].blocks[0].instructions[2].operands[1] = Ref(12);
        tracker.observe(&ctx, "legalize");
        assert_eq!(tracker.first, None);
    }
}
