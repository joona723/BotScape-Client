package net.runelite.client.plugins.botscape;

import java.awt.BorderLayout;
import java.awt.Color;
import java.awt.Component;
import java.awt.Dimension;
import java.awt.GridLayout;
import java.awt.Window;
import java.awt.event.MouseAdapter;
import java.awt.event.MouseEvent;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Supplier;
import javax.swing.BorderFactory;
import javax.swing.DefaultListCellRenderer;
import javax.swing.DefaultListModel;
import javax.swing.JButton;
import javax.swing.JComboBox;
import javax.swing.JDialog;
import javax.swing.JLabel;
import javax.swing.JList;
import javax.swing.JOptionPane;
import javax.swing.JPanel;
import javax.swing.JScrollPane;
import javax.swing.JTabbedPane;
import javax.swing.JTextField;
import javax.swing.ListSelectionModel;
import javax.swing.SwingUtilities;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import net.runelite.client.ui.ColorScheme;

/**
 * User-requested: the admin commands as a menu, opened with the § key. The client opens it only when the server says
 * this player is an admin (GET /players/{name}/admin-menu), and the server checks admin again for every command
 * (POST /players/{name}/command runs it as the player playing in this client, never for a bot).
 * Quests: pick one, then Start stepper / Prev / Next / Stepper off, or Complete / Reset it.
 * Commands (user-asked 2026-12-23): every :: command, grouped and searchable; a command's picks (::boss -> the bosses,
 * ::new -> the new content, ::tp -> the places) are listed under it, a double-click runs it.
 */
class AdminMenu
{
	private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(AdminMenu.class);
	private static final String ALL_GROUPS = "All groups";
	private static final String RECENT = "Recent";
	/** Asked once more before they run: they kick, reboot or throw things away. */
	private static final Set<String> CONFIRM = Set.of("reboot", "slowreboot", "kick", "setmod", "reset", "invclear",
		"bankclear", "clearbank", "wornclear", "announce");
	private static AdminMenu open;
	/** The last commands run from the menu, newest first (kept while the client runs). */
	private static final List<String> recent = new ArrayList<>();

	private final JDialog dialog;
	private final Supplier<String> player;
	private final DefaultListModel<Map<String, Object>> model = new DefaultListModel<>();
	private final JList<Map<String, Object>> list = new JList<>(model);
	private final JTextField filter = new JTextField();
	private final JLabel status = new JLabel(" ");
	private List<Map<String, Object>> quests = new ArrayList<>();

	private final DefaultListModel<Map<String, Object>> commandModel = new DefaultListModel<>();
	private final JList<Map<String, Object>> commandList = new JList<>(commandModel);
	private final DefaultListModel<String> choiceModel = new DefaultListModel<>();
	private final JList<String> choiceList = new JList<>(choiceModel);
	private final JTextField commandFilter = new JTextField();
	private final JComboBox<String> group = new JComboBox<>();
	private final JTextField args = new JTextField();
	private List<Map<String, Object>> commands = new ArrayList<>();
	private boolean filling;

	/** Asks the server (off the client thread) and opens the menu only for an admin. */
	static void toggle(Window owner, Supplier<String> player)
	{
		if (open != null && open.dialog.isShowing())
		{
			open.dialog.dispose();
			open = null;
			return;
		}
		new Thread(() ->
		{
			Map<String, Object> menu = fetch(player.get());
			if (menu == null || !Boolean.TRUE.equals(menu.get("admin")))
			{
				return;   // not an admin (or offline): no menu at all
			}
			SwingUtilities.invokeLater(() ->
			{
				open = new AdminMenu(owner, player);
				open.show(menu);
			});
		}, "botscape-admin-menu").start();
	}

	@SuppressWarnings("unchecked")
	private static Map<String, Object> fetch(String name)
	{
		if (name == null)
		{
			return null;
		}
		try
		{
			Object answer = Gateway.get("/players/" + Gateway.enc(name) + "/admin-menu");
			return answer instanceof Map ? (Map<String, Object>) answer : null;
		}
		catch (Exception e)
		{
			log.warn("Bot Scape: admin menu failed", e);
			return null;
		}
	}

	private AdminMenu(Window owner, Supplier<String> player)
	{
		this.player = player;
		dialog = new JDialog(owner, "Bot Scape admin", java.awt.Dialog.ModalityType.MODELESS);
		dialog.setDefaultCloseOperation(JDialog.DISPOSE_ON_CLOSE);

		JPanel root = new JPanel(new BorderLayout(0, 8));
		root.setBorder(BorderFactory.createEmptyBorder(10, 10, 10, 10));
		root.setBackground(ColorScheme.DARK_GRAY_COLOR);

		JLabel title = new JLabel("Admin only  ·  § closes");
		title.setForeground(BotScapeUi.GOLD);
		root.add(title, BorderLayout.NORTH);

		JTabbedPane tabs = new JTabbedPane();
		tabs.addTab("Commands", commandsTab());
		tabs.addTab("Quests", questsTab());
		root.add(tabs, BorderLayout.CENTER);

		status.setForeground(BotScapeUi.MUTED);
		root.add(status, BorderLayout.SOUTH);

		dialog.setContentPane(root);
		dialog.pack();
		dialog.setLocationRelativeTo(owner);
	}

	private JPanel questsTab()
	{
		JPanel tab = new JPanel(new BorderLayout(0, 8));
		tab.setBackground(ColorScheme.DARK_GRAY_COLOR);
		tab.setBorder(BorderFactory.createEmptyBorder(6, 0, 0, 0));
		filter.setToolTipText("Find a quest");
		onChange(filter, this::refill);
		tab.add(filter, BorderLayout.NORTH);

		list.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
		list.setBackground(ColorScheme.DARKER_GRAY_COLOR);
		list.setCellRenderer(new DefaultListCellRenderer()
		{
			@Override
			public Component getListCellRendererComponent(JList<?> l, Object value, int index, boolean selected, boolean focus)
			{
				@SuppressWarnings("unchecked") Map<String, Object> q = (Map<String, Object>) value;
				String state = String.valueOf(q.get("status"));
				int steps = ((Number) q.getOrDefault("steps", 0)).intValue();
				String text = q.get("name") + (steps > 0 ? "   (" + steps + " steps)" : "   (no steps)");
				JLabel label = (JLabel) super.getListCellRendererComponent(l, text, index, selected, focus);
				label.setForeground(selected ? Color.WHITE : "done".equals(state) ? new Color(0x3ecf6e)
					: "started".equals(state) ? new Color(0xe8b64c) : new Color(0xf0716a));
				label.setBackground(selected ? new Color(0x4a3a1a) : ColorScheme.DARKER_GRAY_COLOR);
				return label;
			}
		});
		JScrollPane scroll = new JScrollPane(list);
		scroll.setPreferredSize(new Dimension(420, 360));
		tab.add(scroll, BorderLayout.CENTER);

		JPanel buttons = new JPanel(new GridLayout(0, 3, 6, 6));
		buttons.setOpaque(false);
		buttons.add(button("Start stepper", () -> selected("quest active ")));
		buttons.add(button("◀ Prev", () -> "quest prev"));
		buttons.add(button("Next ▶", () -> "quest next"));
		buttons.add(button("Stepper off", () -> "quest active off"));
		buttons.add(button("Complete", () -> selected("quest complete ")));
		buttons.add(button("Reset", () -> selected("quest reset ")));
		tab.add(buttons, BorderLayout.SOUTH);
		return tab;
	}

	private JPanel commandsTab()
	{
		JPanel tab = new JPanel(new BorderLayout(0, 8));
		tab.setBackground(ColorScheme.DARK_GRAY_COLOR);
		tab.setBorder(BorderFactory.createEmptyBorder(6, 0, 0, 0));

		commandFilter.setToolTipText("Find a command (name or description)");
		onChange(commandFilter, this::refillCommands);
		group.addActionListener(e -> refillCommands());
		JPanel top = new JPanel(new BorderLayout(6, 0));
		top.setOpaque(false);
		top.add(commandFilter, BorderLayout.CENTER);
		top.add(group, BorderLayout.EAST);
		tab.add(top, BorderLayout.NORTH);

		commandList.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
		commandList.setBackground(ColorScheme.DARKER_GRAY_COLOR);
		commandList.setCellRenderer(new DefaultListCellRenderer()
		{
			@Override
			public Component getListCellRendererComponent(JList<?> l, Object value, int index, boolean selected, boolean focus)
			{
				@SuppressWarnings("unchecked") Map<String, Object> c = (Map<String, Object>) value;
				String desc = html(String.valueOf(c.getOrDefault("desc", "")));
				String text = "<html><b>::" + html(String.valueOf(c.get("name"))) + "</b>&nbsp;&nbsp;<font color='#9a9a9a'>"
					+ desc + "</font></html>";
				JLabel label = (JLabel) super.getListCellRendererComponent(l, text, index, selected, focus);
				label.setForeground(selected ? Color.WHITE : BotScapeUi.GOLD);
				label.setBackground(selected ? new Color(0x4a3a1a) : ColorScheme.DARKER_GRAY_COLOR);
				label.setToolTipText(desc.isEmpty() ? null : "<html><body style='width:320px'>" + desc + "</body></html>");
				return label;
			}
		});
		commandList.addListSelectionListener(e ->
		{
			if (!e.getValueIsAdjusting() && !filling)
			{
				fillChoices();
			}
		});
		commandList.addMouseListener(new MouseAdapter()
		{
			@Override
			public void mouseClicked(MouseEvent e)
			{
				if (e.getClickCount() == 2)
				{
					runCommand();
				}
			}
		});
		JScrollPane scroll = new JScrollPane(commandList);
		scroll.setPreferredSize(new Dimension(420, 250));

		choiceList.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
		choiceList.setBackground(ColorScheme.DARKER_GRAY_COLOR);
		choiceList.setForeground(Color.WHITE);
		choiceList.addListSelectionListener(e ->
		{
			if (!e.getValueIsAdjusting() && !filling && choiceList.getSelectedValue() != null)
			{
				filling = true;
				args.setText(choiceList.getSelectedValue());
				filling = false;
			}
		});
		choiceList.addMouseListener(new MouseAdapter()
		{
			@Override
			public void mouseClicked(MouseEvent e)
			{
				if (e.getClickCount() == 2)
				{
					runCommand();
				}
			}
		});
		JScrollPane choices = new JScrollPane(choiceList);
		choices.setPreferredSize(new Dimension(420, 120));
		choices.setBorder(BorderFactory.createTitledBorder(BorderFactory.createLineBorder(ColorScheme.MEDIUM_GRAY_COLOR),
			"Picks (double-click runs)", 0, 0, null, BotScapeUi.MUTED));

		JPanel middle = new JPanel(new BorderLayout(0, 6));
		middle.setOpaque(false);
		middle.add(scroll, BorderLayout.CENTER);
		middle.add(choices, BorderLayout.SOUTH);
		tab.add(middle, BorderLayout.CENTER);

		args.setToolTipText("Arguments (ex: nex, awakened, 300). Enter runs.");
		args.addActionListener(e -> runCommand());
		JButton run = new JButton("Run");
		run.setFocusable(false);
		run.addActionListener(e -> runCommand());
		JPanel bottom = new JPanel(new BorderLayout(6, 0));
		bottom.setOpaque(false);
		JLabel argsLabel = new JLabel("Args");
		argsLabel.setForeground(BotScapeUi.MUTED);
		bottom.add(argsLabel, BorderLayout.WEST);
		bottom.add(args, BorderLayout.CENTER);
		bottom.add(run, BorderLayout.EAST);
		tab.add(bottom, BorderLayout.SOUTH);
		return tab;
	}

	private static void onChange(JTextField field, Runnable action)
	{
		field.getDocument().addDocumentListener(new DocumentListener()
		{
			public void insertUpdate(DocumentEvent e) { action.run(); }
			public void removeUpdate(DocumentEvent e) { action.run(); }
			public void changedUpdate(DocumentEvent e) { action.run(); }
		});
	}

	private static String html(String s)
	{
		return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
	}

	/** The selected command with the args box (a Recent row is the whole command already). */
	private void runCommand()
	{
		Map<String, Object> c = commandList.getSelectedValue();
		if (c == null)
		{
			status.setText("Pick a command first.");
			return;
		}
		String name = String.valueOf(c.get("name"));
		String text = c.containsKey("full") ? name : (name + " " + args.getText().trim()).trim();
		String first = text.split(" ")[0];
		if (CONFIRM.contains(first) && JOptionPane.showConfirmDialog(dialog, "Run ::" + text + " ?", "Bot Scape admin",
			JOptionPane.OK_CANCEL_OPTION) != JOptionPane.OK_OPTION)
		{
			return;
		}
		recent.remove(text);
		recent.add(0, text);
		while (recent.size() > 15)
		{
			recent.remove(recent.size() - 1);
		}
		send(text);
	}

	private void fillChoices()
	{
		filling = true;
		choiceModel.clear();
		args.setText("");
		Map<String, Object> c = commandList.getSelectedValue();
		Object picks = c == null ? null : c.get("choices");
		if (picks instanceof List)
		{
			for (Object pick : (List<?>) picks)
			{
				choiceModel.addElement(String.valueOf(pick));
			}
		}
		filling = false;
		if (c != null)
		{
			status.setText(c.containsKey("full") ? "Run it again: ::" + c.get("name")
				: "::" + c.get("name") + (choiceModel.isEmpty() ? "  (type args, Enter runs)" : "  (" + choiceModel.size() + " picks)"));
		}
	}

	private void refillCommands()
	{
		if (filling)
		{
			return;
		}
		Map<String, Object> keep = commandList.getSelectedValue();
		String find = commandFilter.getText().trim().toLowerCase().replace("::", "");
		String wanted = (String) group.getSelectedItem();
		List<Map<String, Object>> rows = new ArrayList<>();
		if (RECENT.equals(wanted))
		{
			for (String r : recent)
			{
				rows.add(Map.of("name", r, "desc", "", "full", true));
			}
		}
		else
		{
			for (Map<String, Object> c : commands)
			{
				if (wanted != null && !ALL_GROUPS.equals(wanted) && !wanted.equals(c.get("group")))
				{
					continue;
				}
				String hay = (c.get("name") + " " + c.get("desc") + " " + c.get("choices")).toLowerCase();
				if (find.isEmpty() || hay.contains(find))
				{
					rows.add(c);
				}
			}
		}
		filling = true;
		commandModel.clear();
		int select = -1;
		for (Map<String, Object> c : rows)
		{
			commandModel.addElement(c);
			if (keep != null && keep.get("name").equals(c.get("name")))
			{
				select = commandModel.size() - 1;
			}
		}
		if (select >= 0)
		{
			commandList.setSelectedIndex(select);
		}
		filling = false;
		if (select < 0)
		{
			fillChoices();
		}
	}

	private String selected(String prefix)
	{
		Map<String, Object> q = list.getSelectedValue();
		if (q == null)
		{
			status.setText("Pick a quest first.");
			return null;
		}
		return prefix + String.valueOf(q.get("name")).toLowerCase();
	}

	private JButton button(String text, Supplier<String> command)
	{
		JButton b = new JButton(text);
		b.setFocusable(false);
		b.addActionListener(e ->
		{
			String cmd = command.get();
			if (cmd != null)
			{
				send(cmd);
			}
		});
		return b;
	}

	/** Runs the command on the server (it checks admin again), then reloads the lists and the stepper line. */
	private void send(String command)
	{
		String name = player.get();
		status.setText("…");
		new Thread(() ->
		{
			String result;
			try
			{
				Object answer = Gateway.post("/players/" + Gateway.enc(name) + "/command", Map.of("text", command));
				result = answer instanceof Map && ((Map<?, ?>) answer).get("error") != null
					? String.valueOf(((Map<?, ?>) answer).get("error")) : null;
			}
			catch (Exception e)
			{
				result = "Failed: " + e.getMessage();
			}
			Map<String, Object> menu = fetch(name);
			String error = result;
			SwingUtilities.invokeLater(() ->
			{
				if (menu != null && Boolean.TRUE.equals(menu.get("admin")))
				{
					show(menu);
				}
				status.setText(error != null ? error : "Ran ::" + command + "  (the answer is in your chat)");
			});
		}, "botscape-admin-command").start();
	}

	@SuppressWarnings("unchecked")
	private void show(Map<String, Object> menu)
	{
		Object q = menu.get("quests");
		quests = q instanceof List ? (List<Map<String, Object>>) q : new ArrayList<>();
		refill();
		Object c = menu.get("commands");
		commands = c instanceof List ? (List<Map<String, Object>>) c : new ArrayList<>();
		Set<String> groups = new LinkedHashSet<>();
		groups.add(ALL_GROUPS);
		groups.add(RECENT);
		for (String g : List.of("Bosses & raids", "Minigames", "Teleport", "Stats & gear", "Items & bank", "Progress",
			"Debug", "Server"))
		{
			if (commands.stream().anyMatch(cmd -> g.equals(cmd.get("group"))))
			{
				groups.add(g);
			}
		}
		for (Map<String, Object> cmd : commands)
		{
			groups.add(String.valueOf(cmd.get("group")));
		}
		Object was = group.getSelectedItem();
		filling = true;
		group.removeAllItems();
		for (String g : groups)
		{
			group.addItem(g);
		}
		group.setSelectedItem(was != null && groups.contains(was) ? was : ALL_GROUPS);
		filling = false;
		refillCommands();
		Object stepper = menu.get("stepper");
		if (stepper instanceof Map)
		{
			Map<String, Object> s = (Map<String, Object>) stepper;
			status.setText("Stepper: " + s.get("quest") + "  step " + num(s.get("step")) + "/" + num(s.get("steps")));
		}
		else
		{
			status.setText("Stepper off.");
		}
		if (!dialog.isShowing())
		{
			dialog.setVisible(true);
		}
	}

	private static String num(Object o)
	{
		return o instanceof Number ? String.valueOf(((Number) o).intValue()) : String.valueOf(o);
	}

	private void refill()
	{
		Map<String, Object> keep = list.getSelectedValue();
		String find = filter.getText().trim().toLowerCase();
		model.clear();
		for (Map<String, Object> q : quests)
		{
			if (find.isEmpty() || String.valueOf(q.get("name")).toLowerCase().contains(find))
			{
				model.addElement(q);
				if (keep != null && keep.get("name").equals(q.get("name")))
				{
					list.setSelectedIndex(model.size() - 1);
				}
			}
		}
	}
}
