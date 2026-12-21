// Print vtable slots (offset -> function) for classes whose name matches a regex.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.symbol.*;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import java.io.*;
import java.util.regex.*;

public class DumpVtables extends GhidraScript {
    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        Pattern pat = Pattern.compile(args[0]);
        File out = new File(args[1], currentProgram.getName() + ".vtables.txt");
        try (PrintWriter w = new PrintWriter(new FileWriter(out))) {
            SymbolIterator it = currentProgram.getSymbolTable().getAllSymbols(true);
            while (it.hasNext()) {
                Symbol s = it.next();
                if (!s.getName().contains("vftable")) continue;
                String cls = s.getParentNamespace().getName(true);
                if (!pat.matcher(cls).find() || s.isExternal()) continue;
                w.println("== " + cls + " " + s.getName() + " @ " + s.getAddress());
                Address a = s.getAddress();
                for (int i = 0; i < 64; i++) {
                    Address slot = a.add(i * 4L);
                    if (i > 0 && currentProgram.getSymbolTable().getPrimarySymbol(slot) != null
                            && currentProgram.getSymbolTable().getPrimarySymbol(slot).getName().contains("vftable")) break;
                    long ptr = getInt(slot) & 0xffffffffL;
                    Address tgt = toAddr(ptr);
                    Function f = getFunctionAt(tgt);
                    String name = f != null ? f.getName(true) : (getSymbolAt(tgt) != null ? getSymbolAt(tgt).getName(true) : null);
                    if (name == null) break;
                    w.printf("  +0x%02x  %s%n", i * 4, name);
                }
            }
        }
    }
}
