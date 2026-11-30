import sys


def main():
    if len(sys.argv) > 1 and sys.argv[1] in {"-h", "--help", "exact", "similar-media", "backup-tree", "verify-backup"}:
        from src.backup_tree import run_cli
        return run_cli(sys.argv[1:])
    if "--web" in sys.argv:
        try:
            from src.web_app import start_web_gui
            start_web_gui(auto_open=False)
            return
        except Exception as e:
            print(f"Failed to start Web GUI: {e}")
            sys.exit(1)

    from src.organiser import organise_files, print_summary
    from src.duplicate_handler import handle_duplicates, print_duplicate_report
    from src.undo_manager import undo_manager
    from src.compressor import compress_files, print_compression_summary, get_compression_settings
    import src.config

    source = None
    destination = None
    current_threshold = src.config.get_threshold()
    
    while True:
        print("\nClean-Backup: Photo & Video Organizer")
        print("-------------------------------------")
        print("\nOptions:")
        print("  [1] Organize files by date")
        print("  [2] Find duplicate images")
        print("  [3] Configure Duplicate Sensitivity")
        print("  [4] Undo Last Operation")
        print("  [5] Compress Images & Videos")
        print("  [6] Start Web GUI (localhost)")
        print("  [Q] Quit")
        
        mode = input("\nSelect mode: ").strip().upper()
        
        if mode == "Q":
            break
            
        if mode == "4":
             print("\n--- Undo / Rollback ---")
             sessions = undo_manager.list_sessions()
             if not sessions:
                 print("No undo history found.")
                 continue
                 
             print("Available sessions:")
             for i, sess in enumerate(sessions):
                 print(f"  [{i+1}] Session {sess['id']} ({sess['count']} actions)")
             
             choice = input("\nSelect session to revert (or 'L' for Latest): ").strip().upper()
             
             target_session = None
             if choice == 'L' or choice == '':
                 target_session = sessions[0]
             elif choice.isdigit():
                 idx = int(choice) - 1
                 if 0 <= idx < len(sessions):
                     target_session = sessions[idx]
             
             if target_session:
                 confirm = input(f"Are you sure you want to revert {target_session['count']} actions from {target_session['id']}? (y/n): ")
                 if confirm.lower() == 'y':
                     if undo_manager.undo_session(target_session['path']):
                         print("\n✅ Undo operation completed")
                     else:
                         print("\n⚠️  Some actions could not be reverted and were left in place.")
                         print("   Check the log, then retry the same session.")
             else:
                 print("Invalid selection.")
             
             continue

        if mode == "3":
            print(f"==> Current Sensitivity Threshold (Active): {current_threshold}")
            print("\n--- Duplicate Detection Sensitivity ---")
            print("1. Matching visual hashes -> Threshold: 0 (different files can match)")
            print("2. Standard (Default) -> Threshold: 5 to 7 (Catches resized images, format changes)")
            print("3. Aggressive (Loose) -> Threshold: 10+ (Might catch burst photos or very heavy edits)")
            
            try:
                val = int(input("Enter custom Hamming distance threshold: ").strip())
                if val < 0:
                    print("❌ Threshold cannot be negative. Setting to 0.")
                    val = 0
                elif val > 25:
                    print("❌ Threshold too high (max 25). Setting to 25.")
                    val = 25
                
                current_threshold = val
                src.config.save_config("phash_threshold", val)
                print(f"✅ Sensitivity set to Threshold: {current_threshold} (Saved)")
            except ValueError:
                print("❌ Invalid input. Keeping current threshold.")
            continue
        
        if mode == "2":
            # Duplicate detection only (Rust-powered)
            source = input("Enter folder to scan for duplicates: ").strip()
            if source:
                print("\nDuplicate handling options:")
                print("  [R] Report visually similar images")
                print("  [M] Move byte-identical image copies")
                print("  [C] Copy byte-identical duplicates (keeps originals)")
                print("  [D] Delete byte-identical duplicates (keep one)")
                
                action_choice = input("Select action (R/M/C/D): ").strip().upper()
                action_map = {"R": "report", "M": "move", "C": "copy", "D": "delete"}
                action = action_map.get(action_choice, "report")
                
                duplicates_dir = None
                if action in ("move", "copy"):
                    duplicates_dir = input("Enter destination folder for duplicates: ").strip()
                    if not duplicates_dir:
                        print("❌ Destination folder is required. Aborting.")
                        continue
                
                if action == "delete":
                    confirm = input("⚠️  This will DELETE files. Type 'yes' to confirm: ")
                    if confirm.lower() != 'yes':
                        print("Cancelled.")
                        continue
                
                print(f"\n⏳ Scanning for duplicates (Threshold: {current_threshold})...")
                report = handle_duplicates(source, duplicates_dir=duplicates_dir, action=action, threshold=current_threshold)
                print_duplicate_report(report)
                
                if report.duplicates_moved > 0:
                    action_word = "moved" if action == "move" else "copied" if action == "copy" else "deleted"
                    print(f"✅ {report.duplicates_moved} duplicate files {action_word}")
            # Loop back to menu instead of returning? 
            # Original code returned. I'll continue loop for better UX.
            continue
        
        if mode == "1":
            source = input("Enter source folder path: ")
            destination = input("Enter destination folder path: ")
            
            if source and destination:
                # Ask user for move or copy preference
                print("\nChoose operation:")
                print("  [M] Move files (removes from source)")
                print("  [C] Copy files (keeps originals)")
                choice = None
                while(choice!='C' and choice!='M'):
                    choice=input("Enter choice (M/C): ").strip().upper()
                    
                    if choice == 'C':
                        operation = 'copy'
                    else:
                        operation = 'move'
                
                # Ask about duplicate detection
                check_dups = input("\nSkip byte-identical files already backed up? (y/n): ").strip().lower()
                check_duplicates = (check_dups == 'y')
                
                if check_duplicates:
                    print("  Each skipped file must match a destination copy byte-for-byte.")
                
                print("  Files with similar names are retained; naming conflicts receive a unique suffix.")
                stats = organise_files(source, destination, operation, check_duplicates=check_duplicates, duplicate_threshold=current_threshold)
                print_summary(stats, operation)
                
                print("Check logs for detailed information!")
            else:
                print("Source and Destination paths are required.")
            continue
        
        if mode == "5":
            # Compression mode
            print("\n--- Compress Images & Videos ---")
            source = input("Enter source folder path: ").strip()
            
            if not source:
                print("Source folder is required.")
                continue
            
            output = input("Enter output folder path for compressed files: ").strip()
            if not output:
                print("Output folder is required.")
                continue
            
            # Ask for file types
            print("\nWhat to compress:")
            print("  [1] Images only")
            print("  [2] Videos only")
            print("  [3] Both images and videos")
            
            type_choice = input("Select option (1/2/3): ").strip()
            type_map = {"1": "images", "2": "videos", "3": "both"}
            file_types = type_map.get(type_choice, "both")
            
            # Ask for compression level
            print("\n--- Compression Level ---")
            print("  [1] High Quality (minimal compression, larger files)")
            print("      Images: Quality=95, Videos: CRF=18 (visually lossless)")
            print()
            print("  [2] Balanced (recommended)")
            print("      Images: Quality=85, Videos: CRF=23")
            print()
            print("  [3] Maximum Compression (smaller files, still good quality)")
            print("      Images: Quality=75, Videos: CRF=28")
            
            level_choice = input("\nSelect compression level (1/2/3): ").strip()
            level = int(level_choice) if level_choice in {"1", "2", "3"} else 2
            
            settings = get_compression_settings(level)
            print(f"\n✓ Using compression level {level}: {settings['description']}")
            
            # Confirm
            confirm = input(f"\nCompress {file_types} from '{source}' to '{output}'? (y/n): ").strip().lower()
            if confirm != 'y':
                print("Cancelled.")
                continue
            
            print("\n⏳ Compressing files... This may take a while.")
            print("   (Videos require FFmpeg to be installed)")
            
            stats = compress_files(source, output, level=level, file_types=file_types)
            print_compression_summary(stats)
            
            if stats.errors > 0:
                print(f"\n⚠️  {stats.errors} files failed to compress. Check logs for details.")
            
            continue

        if mode == "6":
            try:
                from src.web_app import start_web_gui
                start_web_gui()
            except ImportError as e:
                print("\n❌ Web GUI dependencies are missing.")
                print("Install with: uv pip install flask")
                print(f"Details: {e}")
            except Exception as e:
                print(f"\n❌ Failed to start Web GUI: {e}")
            continue
            
        print("Invalid option. Please try again.")

if __name__ == "__main__":
    main()
